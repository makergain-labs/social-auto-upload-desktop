"""Single source of truth for Sadou platform metadata and capabilities."""

from sadou.platforms.registry import (
    PLATFORM_REGISTRY,
    PlatformSpec,
    all_platform_keys,
    export_manifest_platforms,
    export_telemetry_platforms,
    full_chrome_headless_platforms,
    get_platform_spec,
    list_platform_specs,
    login_runtime_flag_platforms,
    native_api_platforms,
    non_browser_profile_platforms,
    platform_cookie_domains_map,
    platform_embedded_sync_domains,
    runtime_flag_platforms,
    unsafe_timeout_api_platforms,
    unsupported_embedded_sync_platforms,
)

__all__ = [
    "PLATFORM_REGISTRY",
    "PlatformSpec",
    "all_platform_keys",
    "export_manifest_platforms",
    "export_telemetry_platforms",
    "full_chrome_headless_platforms",
    "get_platform_spec",
    "list_platform_specs",
    "login_runtime_flag_platforms",
    "native_api_platforms",
    "non_browser_profile_platforms",
    "platform_cookie_domains_map",
    "platform_embedded_sync_domains",
    "runtime_flag_platforms",
    "unsafe_timeout_api_platforms",
    "unsupported_embedded_sync_platforms",
]
