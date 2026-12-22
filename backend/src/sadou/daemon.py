"""CLI entrypoint for launching the Sadou local Python daemon."""

from __future__ import annotations

import argparse
import json
import os
import socket
from pathlib import Path

import uvicorn

from sadou import __version__
from sadou.app import create_app
from sadou.config import (
    DEFAULT_ALLOWED_ORIGINS,
    DEFAULT_HOST,
    DEFAULT_PORT,
    Settings,
    configure_utf8_stdio,
    default_home_dir,
    ensure_secure_dir,
)
from sadou.security import generate_token, write_daemon_info, write_daemon_token


def _cleanup_daemon_info(info_path: Path, own_pid: int) -> None:
    try:
        raw = info_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if data.get("pid") == own_pid:
            info_path.unlink(missing_ok=True)
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        return


def run_daemon(
    *,
    home_dir: Path | None = None,
    port: int = DEFAULT_PORT,
    host: str = DEFAULT_HOST,
    dev_origins: tuple[str, ...] = (),
) -> None:
    """Bind strictly to 127.0.0.1, write 0600 token & daemon.json, and serve FastAPI."""
    if host != "127.0.0.1":
        raise ValueError("SAU Daemon must bind strictly to 127.0.0.1")

    resolved_home = Path(home_dir).expanduser().resolve() if home_dir else default_home_dir()
    allowed_origins = DEFAULT_ALLOWED_ORIGINS + tuple(
        o.strip() for o in dev_origins if o.strip() and o.strip() not in DEFAULT_ALLOWED_ORIGINS
    )
    settings = Settings(
        home_dir=resolved_home,
        host=host,
        port=port,
        allowed_origins=allowed_origins,
    )

    ensure_secure_dir(settings.home_dir, mode=0o700)
    ensure_secure_dir(settings.profiles_dir, mode=0o700)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        sock.listen(128)
        actual_port = int(sock.getsockname()[1])

        token = generate_token()
        own_pid = os.getpid()
        write_daemon_token(settings.token_path, token)
        write_daemon_info(
            settings.daemon_info_path,
            host=host,
            port=actual_port,
            pid=own_pid,
            version=__version__,
        )

        app = create_app(
            settings,
            token=token,
            bound_port=actual_port,
            enable_scheduler=True,
        )
        config = uvicorn.Config(
            app=app,
            host=host,
            port=actual_port,
            log_level="info",
        )
        server = uvicorn.Server(config)
        app.state.shutdown_callback = lambda: setattr(server, "should_exit", True)
        try:
            server.run(sockets=[sock])
        finally:
            _cleanup_daemon_info(settings.daemon_info_path, own_pid)
    finally:
        sock.close()


def main(argv: list[str] | None = None) -> None:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Run the Sadou local Python daemon")
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override state directory (default: $SADOU_HOME or ~/.sadou)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Loopback TCP port to bind (0 for ephemeral, default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=DEFAULT_HOST,
        help="Loopback host (must be 127.0.0.1)",
    )
    parser.add_argument(
        "--dev-origin",
        action="append",
        default=[],
        dest="dev_origins",
        help="Extra allowed Origin header for local Vite UI preview (dev only, repeatable)",
    )
    args = parser.parse_args(argv)
    run_daemon(
        home_dir=args.home,
        port=args.port,
        host=args.host,
        dev_origins=tuple(args.dev_origins),
    )


if __name__ == "__main__":
    main()
