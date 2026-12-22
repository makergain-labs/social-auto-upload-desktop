"""Daemon-wide exclusive lifecycle lease manager keyed by physical profile directory."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sau_desktop.browser import profile_dir_identity_key

logger = logging.getLogger(__name__)


class AccountBusyError(RuntimeError):
    """Raised when an account profile is already held by another active operation."""

    def __init__(
        self,
        message: str,
        *,
        account_id: str,
        holder_kind: str,
        holder_label: str,
    ) -> None:
        super().__init__(message)
        self.account_id = account_id
        self.holder_kind = holder_kind
        self.holder_label = holder_label


@dataclass(frozen=True)
class AccountLease:
    """Exclusive ownership token for one physical account profile directory."""

    profile_key: str
    account_id: str
    owner_kind: str
    owner_id: str
    label: str
    acquired_at: str


class AccountLockManager:
    """Coordinates exclusive access across login, check, publish, clear, and delete."""

    def __init__(self, *, on_release: Callable[[str], None] | None = None) -> None:
        self._lock = threading.RLock()
        self._leases: dict[str, AccountLease] = {}
        self._on_release = on_release

    def set_on_release(self, callback: Callable[[str], None] | None) -> None:
        with self._lock:
            self._on_release = callback

    def _lease_keys(self, profile_dir: str, account_id: str) -> tuple[str, ...]:
        phys_key = profile_dir_identity_key(profile_dir)
        keys = [phys_key]
        try:
            import os

            path_key = "path:" + os.path.normcase(str(Path(profile_dir).expanduser().resolve()))
        except OSError:
            path_key = "path:" + str(profile_dir)
        if path_key not in keys:
            keys.append(path_key)
        if account_id:
            keys.append(f"acc:{account_id}")
        return tuple(keys)

    def try_acquire(
        self,
        profile_dir: str,
        *,
        account_id: str,
        owner_kind: str,
        owner_id: str,
        label: str,
    ) -> AccountLease:
        if owner_kind != "delete":
            try:
                Path(profile_dir).expanduser().mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        keys = self._lease_keys(profile_dir, account_id)
        primary_key = keys[0]
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            for k in keys:
                existing = self._leases.get(k)
                if existing is not None:
                    if existing.owner_id == owner_id and existing.owner_kind == owner_kind:
                        return existing
                    raise AccountBusyError(
                        f"该账号正在执行「{existing.label}」，请完成后再试",
                        account_id=account_id,
                        holder_kind=existing.owner_kind,
                        holder_label=existing.label,
                    )
            lease = AccountLease(
                profile_key=primary_key,
                account_id=account_id,
                owner_kind=owner_kind,
                owner_id=owner_id,
                label=label,
                acquired_at=now,
            )
            for k in keys:
                self._leases[k] = lease
            return lease

    def release(self, lease: AccountLease | None) -> bool:
        if lease is None:
            return False
        released = False
        callback: Callable[[str], None] | None = None
        with self._lock:
            matched_keys = [
                k
                for k, cur in self._leases.items()
                if cur.owner_id == lease.owner_id and cur.owner_kind == lease.owner_kind
            ]
            if matched_keys:
                for k in matched_keys:
                    self._leases.pop(k, None)
                released = True
                callback = self._on_release
        if released and callback is not None:
            try:
                callback(lease.account_id)
            except Exception:
                logger.warning("AccountLockManager on_release callback failed for %s", lease.account_id, exc_info=True)
        return released

    def get_holder(self, profile_dir: str) -> AccountLease | None:
        key = profile_dir_identity_key(profile_dir)
        with self._lock:
            return self._leases.get(key)

    def is_busy(self, profile_dir: str) -> bool:
        return self.get_holder(profile_dir) is not None

    @contextmanager
    def hold(
        self,
        profile_dir: str,
        *,
        account_id: str,
        owner_kind: str,
        owner_id: str,
        label: str,
    ) -> Iterator[AccountLease]:
        lease = self.try_acquire(
            profile_dir,
            account_id=account_id,
            owner_kind=owner_kind,
            owner_id=owner_id,
            label=label,
        )
        try:
            yield lease
        finally:
            self.release(lease)
