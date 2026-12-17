# Android JAR compatibility pilot

This is an independently implemented diagnostic host, not a replacement TV client.
Only real home/category/search/detail/player calls followed by NAS video decoding can
pass. A missing host dependency is a compatibility failure, not evidence that the
upstream video station is dead. Pilot results never enter the subscription automatically.

The Android SDK/emulator is supplied by the pinned budtmo/docker-android image.
The NAS sandbox has no network interface, published ports, Docker socket, or NAS
business data mount. Public HTTP(S) requests use a temporary Unix-socket proxy with
public-address validation. A maximum 3 GB / 1.5 CPUs is reserved for the on-demand
container; it must be stopped after testing. Start/stop with environment.py.
The low-RAM experiment uses emulator -lowram with 1024 MB guest RAM and requires
at least 3 GiB available host RAM before launch. Its production readiness must
be established with actual NAS tests; the cap does not guarantee a successful boot.

Host libraries downloaded from https://repo.maven.apache.org/maven2/:
- OkHttp 3.12.13 — Apache-2.0
- Okio 1.17.5 — Apache-2.0
- Gson 2.10.1 — Apache-2.0
- jsoup 1.15.4 — MIT

The downloaded POMs preserve component metadata and license references in libs/.
JAR archives preserve their own META-INF license notices. These dependencies are
not copied into the main web/worker image. APK build outputs and the local debug
signing key are excluded from Git. The sample JAR itself comes from the user's
source pool and is never part of this repository.

A minimal Spider API surface cannot cover every TVBox/影视仓 host extension,
ARM-only native library, WebView flow, private proxy protocol, or login requirement.
Such cases must be reported as unverified/unsupported, never as playback passed.

For offline compatibility development only, IPTV_PROBE_ADB selects an existing
local adb, IPTV_PROBE_SERIAL selects a dedicated emulator (default emulator-5554),
and IPTV_PROBE_APK selects a compiled APK. IPTV_PROBE_PROXY_PORT is a temporary
loopback-only proxy port. Reports explicitly label desktop versus NAS execution.
The local emulator is a development environment, not the NAS networkless sandbox.
IPTV_PROBE_LIMIT defaults to 20 (0 means all unique loader/api/ext combinations);
IPTV_PROBE_SECONDS defaults to 18000 and is capped at 18000. Reports retain target,
tested and remaining counts; a completed job does not imply all targets passed.
