# Changelog

All notable changes to Universal Chess will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.0] - Unreleased

### Overview

Universal Chess 2.0 is a major rewrite of the DGTCentaurMods project, focusing on
code quality, maintainability, and extensibility. The codebase has been completely
reorganized with proper module structure, comprehensive tests, and modern CI/CD.

### Fixed

- **A five-second BUSY wait aborted a healthy V2 e-paper refresh**: the
  UC8151D driver bounds every BUSY wait -- init, full refresh and partial
  refresh -- with `BUSY_TIMEOUT_SECONDS`, which was five seconds on the
  assumption that a full refresh holds BUSY for well under a second.
  Guillaume ([@Yogilours](https://github.com/Yogilours)) instrumented a V2
  Centaur, found the timeout, and measured the first full refresh at
  5.6 s warm and 8.0 s after 30 minutes at 7 °C
  ([issue #9](https://github.com/adrian-dybwad/Universal-Chess/issues/9)), so
  the wait gave up mid-refresh, the scheduler logged "BUSY not released
  within 5.0s", and the panel was left white. The ceiling is now ten
  seconds. The SSD1680, SSD1685 and JD7966x drivers use it only for init
  handshakes; their refresh waits keep their own 30 s and 40 s ceilings.

- **`minimatch` 10.x in the web-app lockfile was flagged for a DoS via
  globparts amplification**: `@typescript-eslint/typescript-estree` pulled
  `minimatch` 10.2.5 (`CVE-2026-118764` / Dependabot alert 86).
  `typescript-eslint` is raised to `^8.74.0`, whose `typescript-estree`
  depends on `minimatch ^11.0.1` itself, so the lock resolves 11.0.9 with no
  npm override to keep in step with later upgrades. The separate 3.x copies
  used by other tools are outside the advisory range and unchanged.

- **The web app shipped `react-router` 8.3.0, inside six advisories'
  range (8.0.0 - 8.5.0)**: one of them applies to how the app routes, a
  polynomial-time ReDoS in `matchPath` and `matchRoutes` trailing-slash
  handling (`GHSA-x8j4-g9rr-8j87`), through which a crafted URL can stall
  the tab that opens it. The other five concern server rendering, framework
  data loading, `redirect()` and Origin validation, which a `BrowserRouter`
  app does not use. `package.json` now requires `^8.5.4` and the lock
  resolves 8.5.4. The same lockfile refresh moves the build tools'
  `cross-spawn` to 7.1.2 (three Windows-only command-injection advisories)
  and `minimatch` 11 to 11.0.12 (a low-severity cache-key bypass); neither
  is in the bundle the board serves.

- **CodeQL flagged the legacy-CA probe CORS header as HTTP response
  splitting**: `Access-Control-Allow-Origin` was set from the request
  `Origin` after an allowlist check. The probe now returns the matching
  member of the board-built allowlist (and refuses CR/LF) so the response
  never echoes raw request header bytes.

- **CodeQL flagged the served-certificate TLS client for allowing TLS 1.0
  / 1.1**: `fetch_presented_der` used `PROTOCOL_TLS_CLIENT` without a
  floor. The client context now sets `minimum_version` to TLS 1.2 (the
  handshake still only reads peer certificate bytes for an exact DER
  match).

- **Code taken from BlueZ and Colin M.L. Burnett was not credited**: the BLE
  manager (`managers/ble.py`) and the Chessnut, Millennium and Pegasus BLE
  simulators carry the D-Bus scaffolding of BlueZ's
  `test/example-gatt-server` and `test/example-advertisement` scripts, which
  are LGPL-2.1-or-later: the interface constants, `find_adapter`, and the
  `Application`, `Service`, `Characteristic` and `Advertisement` classes.
  The knight on the board's Original Centaur menu row is drawn from points
  sampled from Burnett's chess knight (`Chess_ndt45.svg`). Nothing in the
  repository named either source. `THIRD_PARTY_NOTICES.md` now lists those
  files: the BlueZ code under a new Code section, used under the GPL as
  section 3 of the LGPL v2.1 permits, and the knight under the existing
  Cburnett entry's BSD-style licence. Each file's header says which part
  came from where.

- **Held BACK in Original Centaur translate mode did nothing on a stock
  board**: the serial tap that watches for the gesture parks `/dev/ttyS0`
  behind a PTY with bare `sudo mv` / `stty` / `ln` / `fuser`, and the package
  granted none of those. On a Trixie image with no blanket NOPASSWD rule,
  sudo died with "a terminal is required to read the password", the move
  never created `/dev/ttyS0.real`, the tap logged "could not open port", and
  BACK was never observed. The project's own sudo-grant audit already listed
  those call sites as owed a pinned helper. The tap now routes every
  privileged step through `scripts/uc-centaur-serial-admin`, which the
  package grants passwordless sudo on and which accepts only that whitelist
  (including a restore that reconciles a udev-recreated duplicate UART
  instead of overwriting an unrelated node). Callers use `sudo -n` and
  surface failures instead of swallowing them. Guillaume
  ([@Yogilours](https://github.com/Yogilours)) reported the failure from a
  stock board, traced it to the missing grants and the unchecked
  `subprocess.run`, and wrote the helper -- its whitelist, node checks and
  restore reconciliation ship as written, with a new docstring and type
  annotations -- along with the scoped sudoers rule
  ([issue #9](https://github.com/adrian-dybwad/Universal-Chess/issues/9)).

- **Web "Return to Universal Chess" left the board on "Board retry N"**:
  after the serial tap worked, the web endpoint signalled Centaur, slept one
  second, and restarted `universal-chess.service` from the separate web
  process. That restart could kill the main process while SerialTap was still
  restoring `/dev/ttyS0`, leaving the node as a stale PTY link. The endpoint
  no longer restarts anything: it only ends Centaur (in translate mode through
  the board process, as described in the next entry), and the blocked board
  process finishes UART restore and restarts itself. When it has to stop
  Centaur itself it uses the pinned `uc-centaur-launch stop`, because direct
  mode runs Centaur as root, where a plain `pkill` from the web service user
  is refused and Centaur would keep running while the page reported success.
  Guillaume ([@Yogilours](https://github.com/Yogilours)) found the race on a
  physical board, with `/dev/ttyS0` still linked to a PTY while the UART sat
  at `/dev/ttyS0.real`, and proposed leaving the restart to the board process
  ([issue #9](https://github.com/adrian-dybwad/Universal-Chess/issues/9)).

- **Returning from Original Centaur lost its settings, saved games and
  clocks**: the DGT software writes them, and deletes
  `settings/running.info`, only when Play/Pause is held to power the board
  off. Both returns -- holding BACK on the board and Return to Universal
  Chess on the web -- ended Centaur with SIGTERM instead, so a change made in
  Centaur was gone at its next launch. Guillaume
  ([@Yogilours](https://github.com/Yogilours)) worked this return out on a
  physical board -- what `running.info` signals, the serial frames of the long
  press, and letting the DGT software save and exit by itself with only its
  sleep command dropped -- along with the safeguards kept here: a real
  Play/Pause press wins, unrecognised traffic passes through untouched, and
  split or grouped frames are handled
  ([issue #9](https://github.com/adrian-dybwad/Universal-Chess/issues/9)).
  In translate mode the serial tap now replays it: one idle key reply on its
  way to Centaur becomes the PLAY key-down and, 3.02 s later, another becomes
  the key-up, each addressed like the reply it replaces. Once
  `running.info` is gone the tap drops the one sleep command that follows,
  so the board stays powered for Universal Chess. The web return reaches the
  same sequence through the board process. A real Play/Pause press abandons
  the return. SIGTERM is now only a fallback, through the pinned
  `uc-centaur-launch stop`: when `running.info` is absent at the request,
  when it is still present 15 s later, or when Centaur is still running 30 s
  after its save. Direct mode has no tap, so it still stops Centaur.

- **Original Centaur stayed on its launch splash when its engine could not
  run**: the DGT software starts its engine before it paints anything, and
  when that engine exits it neither paints nor exits. With Original DGT
  Stockfish missing `libstdc++.so.6`, the panel kept the launch splash,
  Universal Chess stayed stopped, and holding BACK first waited out a save
  Centaur would never make. The Centaur engine proxy now tells the board
  process when the engine exits before Centaur has finished with it, whether
  a command to the engine fails or the engine's output ends while Centaur
  waits for a reply. The board then stops Centaur through the pinned
  `uc-centaur-launch stop`, in both modes. The panel names the engine that
  stopped as Universal Chess comes back, and the Event Log records the
  engine, its exit status, and where to reinstall or replace it. The engine
  name comes from the board's own Original Centaur setting, and only an
  integer exit status is read from the report. A report with no session
  running is ignored. Before tearing anything down, the launch now also
  checks, with the proxy's own lookup, that the configured engine is
  installed. If it is not, the launch is refused, the panel names the
  missing engine for three seconds, the Event Log says how to fix it, and
  the menu returns with Universal Chess still running.

- **Original Centaur's hint showed one move instead of the three best, and
  its Friendly and Challenging levels played the engine's best move**: the
  Centaur engine proxy clamped every MultiPV Centaur sent to 1 for every
  engine but Original DGT Stockfish. Centaur sets MultiPV per level -- 10 at
  Friendly and Challenging, 3 at Expert, captured from its UCI stream on a
  board -- and resends it on every level change. Its hint draws the top
  lines, and Friendly and Challenging choose the computer's move among the
  candidate lines, so with one line the hint had one move and those levels
  had nothing to choose from. The clamp came from a wrapper written while
  the engine was crashing, on the theory that MultiPV ran the board out of
  memory; the crash was a missing NNUE network file, and on a Pi Zero 2 W
  Stockfish 17.1 at Hash 16 MB peaks at 161-176 MB whether MultiPV is 1 or 3.
  The proxy now passes Centaur's MultiPV through unchanged for every engine,
  and it no longer sends a MultiPV from the engine profile, which would have
  replaced Centaur's choice for the whole session. Hash stays capped at
  16 MB. Searching more lines costs depth: in two seconds Stockfish 17.1
  reaches 10-11 plies instead of 13 in a middlegame at three lines. Engines
  that do not advertise MultiPV never receive it, and Drawfish and Worstfish
  print only a best move, so their hint remains one move.

- **The Original Centaur card's running check needed `pgrep`**:
  `/api/system/centaur-status` ran `pgrep -x centaur`, and `pgrep` comes
  from `procps`, which the package does not depend on. On a system without
  it, every poll of the card answered HTTP 500, so the card could not tell
  whether Centaur was running. The check now reads the process table through
  psutil, which the package already depends on, and still matches only a
  process named exactly `centaur`.

- **Translate-mode Centaur logs on 64-bit boards filled with
  `wrong ELF class: ELFCLASS32`**: the display shim is armhf because Centaur
  is armhf, and `LD_PRELOAD` was left in the environment after the shim
  loaded, so every 64-bit child Centaur spawned tried to preload it and
  ld.so logged a line per child. The shim now `unsetenv("LD_PRELOAD")` in
  its constructor once it is mapped, so interposition stays in the Centaur
  process and children inherit a clean environ. Language, display, and sound
  settings that reset on each launch are a separate capture issue: they live
  on the DGT SD data partition, and a board imported from an app-only image
  must recapture and re-import so `settings/` is present (already handled by
  the settings-partition import).

- **The board UART no longer depends on the OS putting the service user in
  `dialout`**: `/dev/ttyS0` is `root:dialout`, and the postinst added the
  service user to `gpio`, `spi`, `kmem`, `bluetooth` and `input`
  but not `dialout`. Raspberry Pi OS puts its first user there, so stock
  boards worked, but an account created another way could not open the board.
  The postinst now adds the service user to `dialout` before starting the
  service.

- **On-device TLS Certificate Authority replaced by a pinned device leaf**:
  Clients were asked to install a board-local CA (`rootCA.pem`). That CA's
  private key lived on the board, so a compromised board could mint a
  certificate for any name every trusting client would accept. The board now
  serves one self-signed `CA:FALSE` leaf (`server.pem`) that clients install
  and pin; it covers only the board hostname and `<hostname>.local`. It
  names no runtime LAN IPs, and no `localhost` or `127.0.0.1`, which would
  let the board's key pose as a service on the loopback of every device that
  installed it while no client reaches the board by those names. A board
  whose leaf a nightly build issued with `localhost` and `127.0.0.1` reissues
  it once without them, keeping its key, and each device installs the new
  certificate from the install page, `http://<hostname>.local/`. On upgrade
  the old CA is deleted after a trust-check probe is recorded; the install
  page, `/cert-cleanup`, and a web
  banner warn browsers that still trust the retired root and give per-OS
  removal steps. mkcert is no longer a package dependency. The probe key is
  owned by the config user so the web process can listen on `:8443`; a
  root-only key left `probe_listening` false, so trust could never be
  proven. The TLS oneshot also reloads nginx with `--no-block` so
  `Before=nginx` cannot deadlock `ExecStartPost`. Port 80 serves only
  read-only bootstrap paths (the install page at `/`, `/cert-cleanup`, `/ca.pem`,
  `/api/tls/legacy`, and the install page's logo, `/icons/logo-full.png`).

- **Browsers that trusted only the old root stopped reaching an upgraded
  board**: once 443 served the new leaf, such a browser failed the TLS
  handshake before any response existed, so its cached service worker served
  a stale shell whose requests all failed, a hard reload showed nothing
  either, and no page, header or worker update from the board could reach it.
  A board that had the mkcert root now keeps serving, on 443, the probe
  certificate that root signed until the owner switches. nginx loads
  `ssl/served.pem` / `served-key.pem`, links the TLS oneshot points at the
  probe during this bridge and at `server.pem` afterwards. The new leaf is
  served on `:8444` (`/tls-ready`, an empty 204) so the certificate banner
  can show whether this browser already trusts it; switching is confirmed,
  needs a login, and reloads the page. A switch made before every device was
  ready can be undone, marked not recommended, while the probe is valid. The
  bridge also ends when the probe expires or a rename leaves its names
  behind; the probe is kept until it expires, so the trust check keeps
  warning. Boards upgraded by earlier 2.0 nightlies start the bridge, which
  reconnects their stranded browsers. Fresh installs never had the root and
  serve the new leaf from the start. Switching and switching back are queued
  as `config/tls-request.json` and applied by the root oneshot, which
  `universal-chess-tls.path` starts; the web process previously wrote the
  root-owned record directly, which failed on a board with a permission
  error. `deploy-to-pi.sh` runs the oneshot before testing the nginx site and
  exits 6 if it fails.

- **The certificate banners were hard to follow**: the app showed up to two
  banners at once, a red warning above a green or orange one, and led with
  "This browser still trusts the old root certificate", two sentences about
  private keys, and a 64-character fingerprint before saying what to do.
  "Switch back" sat beside the red warning as if it were its answer, and an
  amber "if you installed it" notice, which a login could dismiss for every
  visitor, appeared whenever the probe proved nothing. The app and
  the install page now show one banner, chosen from whether this browser trusts
  the old root (`:8443`) and the new certificate (`:8444`), and whether the
  board still serves the old certificate. A browser that trusts neither gets
  "Install the certificate", linking to the board's plain-HTTP install page,
  which it can dismiss for itself; this applies on fresh boards too. One with
  only the old root gets an orange "Install the new certificate". One that
  trusts the new certificate while the board still serves the old one gets a
  green banner saying that browsers without the new certificate will be
  unable to connect after the switch, with the switch button. After the
  switch, one that still trusts the old root gets a red "Remove an old
  certificate from this device", naming it and saying the update deleted it
  and its key from the board, with a "Remove it" button to the
  removal steps and a "Switch back to the old certificate (not recommended)"
  link. The fingerprint is on the removal page only. `/api/tls/legacy` now
  reports the `:8444` address after the switch too, because a page that
  loaded over 443 does not prove trust: the browser's warning may have been
  clicked through. The board-wide dismissal, `POST /api/tls/legacy/dismiss`,
  is removed; a dismissal queued by an earlier build is discarded.

- **The certificate banner was in English whatever the app language**: its
  titles, explanations, buttons, progress lines and switch confirmations
  were written into the component, so a German app showed "Install the
  certificate" beside German navigation. They now come from the translation
  bundles in all nine app languages, with the board address and the old
  certificate's name filled in, and the commands and addresses unchanged.

- **The certificate install and removal pages were in English whatever the
  board language**: the install page, `/cert-cleanup` and the per-device removal
  steps had their text written into the templates and the step builder, so a
  board set to German linked from a German banner to English instructions.
  Their headings, explanations, buttons and steps now come from the board's
  translation bundle in all nine languages, read on every request so a
  language change applies without a restart. Commands, file paths,
  fingerprints and the names of operating-system and browser menus stay as
  the device shows them in English, because the pages cannot know the
  device's own language.

- **The certificate fingerprint wrapped in the middle of a byte**: the
  install page and the System tab's HTTPS Certificate card set
  `word-break: break-all`, so the browser split the fingerprint at any
  character, leaving pieces such as "8B:3" / "8:FA" or a lone final "2", and
  on the install page it also split the sentence before it mid-word. The
  fingerprint now sits on its own line and may break only after a colon
  (`<wbr>`, which copies as nothing, so a pasted fingerprint is unchanged),
  with `text-wrap: balance` evening the lines.

- **Side markers and the text-size sample stayed in English**: the players
  line on the board, Analyze and Games pages marked the sides "(W)" and "(B)"
  in every language, so a German black player was "(B)" rather than "(S)",
  and the Text Size preview read "knight eyes d5". Both now come from the
  translation bundles, the sample with each language's knight letter. The
  Lichess Lobby title, its Accounts button and Seek fell back to English text
  when the catalog lacked their entry; they now show the entry's id, as the
  other catalog labels do. A lint rule now rejects literal text in JSX and in
  the attributes a user reads or hears (`aria-label`, `title`,
  `placeholder`, `alt`, `label`), so new text must go through the bundles.

- **The engine-wait alert ran off the strip in Italian and Turkish**: the
  check that each language's ENGINE WAITS text fits the 128-pixel alert strip
  measured it with Pillow's built-in font, which ignores the requested size,
  so it passed whatever the text. On the board's own font "MOTORE ATTENDE" is
  133 pixels wide and "MOTOR BEKLİYOR" 130, so both lost letters at the edges.
  They now read "ATTESA MOTORE" and "MOTOR BEKLER", and the check, with the
  other text-fit checks for the board's panels, measures with the board's
  font.

- **The removal page told browsers that had the new certificate to install
  it**: `/cert-cleanup` ended its opening text with "Install the new device
  certificate from the install page after removing the CA" and linked back to
  the install page, but after the switch the board's HTTPS port serves only
  the new certificate, so a browser reading the page over HTTPS already trusts
  it. The page also called the certificate "the old Universal Chess CA", a
  name no trust store shows, and explained it as a Certificate Authority that
  "can vouch for any website". The page is now titled "Remove the old
  certificate from this device" and says, using the recorded name, that the
  update deleted the certificate and its key from the board while devices that
  installed it still trust it. Over HTTPS it links back to the board; over
  HTTP, where the device may lack the new certificate, it keeps the link to
  the install page and adds a line to install it from the board's HTTP
  address. The per-platform steps said "root" throughout ("find the root you
  want to remove"); they now say "certificate", keeping only names the
  operating system shows, such as Windows' Trusted Root Certification
  Authorities, and the commands are unchanged. Each platform also gains an
  "Other certificates you added" section, saying where to remove any other
  certificate the user or an app added, since each can make fake websites
  look genuine in the same way, and to ask an employer or school before
  removing one of theirs. On a board with no recorded certificate the removal
  steps are already the generic ones, so the section is left out.

- **The removal page's lists did not say what to look for**: on macOS the list
  steps ran `security dump-trust-settings` for each trust domain, which prints
  ten trust-setting lines per certificate, and dumped both keychains, which
  include developer certificates macOS stores but does not trust, so a Mac
  with a dozen old `mkcert root@...` certificates produced hundreds of lines
  with nothing marking the board's. The macOS list is now one command that
  prints one line per trusted certificate: its SHA-1, which the removal
  commands delete by, and its name. The trust lists print names only, so
  each is looked up in the keychains by its exact name, and a trusted name in
  no keychain is printed as such. Linux prints each file with its subject and
  SHA-256 on one line, and Windows keeps the thumbprint column. The macOS and
  Windows removal steps quoted the SHA-256 while their commands deleted by
  SHA-1; they now quote the SHA-1, and the key shows both. Above
  the steps, a key names the entry to keep (the board's new certificate, by
  its common name), the one to remove (the board's old certificate), and what
  to review: every other `mkcert` name, which can vouch for any website with a
  key still on the device that made it, and any unrecognised name, asking an
  employer or school first. Long fingerprints in the steps now wrap instead of
  running off the page.

- **A switch back could tell a ready browser to install the new certificate**:
  the banner's two trust checks (`:8444/tls-ready` and `:8443/legacy-ca-probe`)
  gave up after 5 seconds, and a check that gave up was read the same as one
  the browser refused. After a switch back, the first connection to those ports
  sometimes outlasted the 5 seconds, so a browser that trusts the new leaf got
  the orange "Install the new certificate" banner, and the red warning was
  missing, until a refresh. A check that times out is now retried once, and a
  second timeout counts as no evidence: a stalled readiness check shows neither
  the install banner nor the switch, and a stalled probe never shows the red
  warning. A prompt failure, which is how a browser refuses an untrusted
  certificate, still counts as a refusal. The install page applies the same rules.

- **One slow client held up every old-root trust probe**: the `:8443` probe
  listener wrapped its listening socket in TLS, so each handshake ran inside
  `accept()` on its single serving thread, and a client that connected
  without finishing its handshake stopped every later probe until it went
  away. It also answered HTTP/1.0 and closed each connection, so every probe
  paid for a new connection and handshake. Each connection's handshake now
  runs on that connection's own thread with a 10-second limit, and answers
  are HTTP/1.1, so a browser reuses one connection for repeated probes; an
  idle connection is closed after 30 seconds.

- **A defect starting the old-root probe listener or reconciling the USB
  gadget mode was logged without its cause**: the web app does both as it
  starts, and caught every exception around each so the app would still
  serve. The probe listener logged any failure as one warning line, and the
  USB gadget reconcile as one debug line, neither with a traceback. An
  unreadable probe certificate or key, or a port already in
  use, is still one warning; any other failure in either step is logged with
  its traceback, and the app still serves.

- **The page reloaded before the board had switched certificates**: after
  switching to the new certificate or back, the banner reloaded the
  page as soon as `/api/tls/legacy` reported the new state. The TLS oneshot
  writes that state about half a second before nginx finishes reloading, so
  the reloaded page could still get the certificate being left. A new
  `GET /api/tls/served` opens a fresh connection to the board's own 443 and
  reports which certificate it presents (`leaf`, `probe`, or `unknown` when
  the connection fails or the certificate is neither), and the banner now
  reloads only once that names the switch's target.

- **An unreachable board looked like a working app with nothing in it**: the
  service worker answered page loads network-first and fell back to its
  stored `index.html`, so a board that was off, or whose certificate the
  browser no longer trusted, opened as the normal app with every request
  failing. The browser never showed its certificate warning, and a hard reload
  changed nothing. The service worker no longer answers page loads or stores
  the app page, so the browser shows its own certificate warning or connection
  error; it still serves the hashed build files and icons it has stored. The
  live board, which kept showing the last position, now shows the "Can't reach
  the board" card after the live connection has been down for 10 seconds, and
  returns to the board when the connection is back. For a board reached over
  HTTPS the card also says the certificate may have changed and links to the
  board's plain-HTTP install page, which loads for a browser that no
  longer trusts the certificate. Browsers take this on from the first build
  they load after the update; a browser that cannot reach the board keeps the
  stored copy until it can.

- **Pages and API calls stalled for seconds over Wi-Fi**: the board left the
  Wi-Fi driver's power management on, so the radio dozed between packets and
  missed some. On a Pi Zero 2 W, 5.4% of TCP segments were resent and 661
  resends waited out a full retransmission timeout; API calls the app answers
  in milliseconds reached the browser after up to 13.8 s, and the app bundle
  took up to 15.5 s instead of 0.6 s. Power management is now switched with
  the power source: off while the charger is connected, on while the board
  runs on battery, and left as the driver set it until the baseboard first
  reports a power source. It changes within one battery poll of plugging in
  or unplugging, and is checked every 60 seconds because the driver turns it
  back on when the Wi-Fi link reconnects. The root Wi-Fi helper gains a
  `power-save on|off` verb for this, covered by its existing grant.

- **A signed-out browser was not asked to log in when a page needed it**:
  content the board shows only after a login loaded quietly without one. The
  Games and Analyze pages showed a Sign in button, the Lichess lobby listed no
  games or challenges and named the account "Unknown", Connectivity showed no
  saved Wi-Fi networks or Lichess accounts, and the update check on the System
  tab stayed silent. Each component also drew its own login dialog, so two
  refused requests on one page could open two dialogs. The app now has one
  login dialog. A page whose content is refused opens it, every request
  refused while it is open waits on it, and one login runs them all again.
  - Cancel drops every waiting request. The page then keeps its Sign in
    button and stops opening the dialog for content it loads, until another
    page is opened; a button that needs a login still opens it.
  - The Lichess lobby's account section says "Sign in to see saved accounts."
    in place of "Unknown".
  - The Players tab no longer reads the Lichess account list, which it does
    not show, so it does not ask for a login.

- **A setting changed while signed out stayed changed after the login was
  cancelled**: Settings saves each change as it is made, and when the board
  refused the save for want of a login the page reported it as a failed save.
  "Could not save. Check your connection and try again." appeared behind the
  login dialog, and on Cancel the control kept the new value the board never
  stored. The save sent again after a login also carried any API key still
  being typed on the Agents tab, which only that agent's Save button is meant
  to write. A refused save now leaves the status line clear while the dialog
  is open. Cancel puts every unsaved control back to the board's value with no
  error. A login saves the form as it stands then, without agent keys, and
  shows "Saved". An agent's Save refused the same way runs again after the
  login and clears its unsaved mark once the key is stored.

- **Chess Engines settings changed while signed out never asked for a login**:
  the Shared engine defaults and Endgame tablebases cards sent their saves
  with no login handling, so a refusal for want of a login read as any other
  failure. Moving Hash, Threads, Move overhead, Probe limit or Probe depth
  showed "Could not save shared engine defaults." with no login dialog, and
  the slider stayed where it was dropped, showing a value the board did not
  hold. It stayed there after every failed save, not only a refused one. Use
  tablebases, Download, Stop download and Remove tablebases showed the
  board's refusal text. Each of these controls now opens the login dialog
  when refused and sends the same change again after the login; Remove
  tablebases does not ask to confirm a second time. Cancel, or a save that
  fails for another reason, puts the control back to the board's value, and
  only the failure shows a message. Both cards share one save path for the
  defaults, which also keeps a value the board's answer lacks at the one
  sent, not at a built-in default.

- **Clear saved key on the Agents tab failed while signed out**: the board
  refuses the request without a login, and the page showed "Could not remove
  the key. Try again." with no way to log in. It now opens the login dialog
  and clears the key after the login without asking to confirm again; Cancel
  keeps the key and shows no failure.

- **Delete selected on Games failed with HTTP 400**: `GET /api/games` sent
  each game's `id` as a JSON string (`"42"`), the Games page posted those
  values back unchanged, and `POST /api/games/delete` accepts only positive
  JSON integers, so every batch was rejected and no game was removed.
  Single-card delete was unaffected because it puts the id in the URL path.
  Game summaries from `/api/games` and `/getgames/<page>` now carry `id` as
  an integer; WebDAV PGN file names are unchanged.

- **The first marked word of a translated Settings sentence lost its
  formatting**: sentences with marked words, such as the HTTPS address on the
  password card, passed their elements to react-i18next as an object keyed
  `0`, `1`, and react-i18next 17 looks `0` up in a list holding that object,
  so the first element was dropped and only its text shown. The HTTPS address
  on the password card was not a link, and the database path, the custom
  engine archive type, the image file name in the import steps, and the
  dot-sourced script name in troubleshooting were plain text instead of code.
  The elements are now passed as a list, and the web app's lint rejects the
  object form.

### Added

- **Centaur pinout from physical continuity**: Pi GPIO numbers for the
  e-paper FPC and the DFL UART were only in driver constants, with no
  destination-pin record. `docs/hardware/centaur-pinout.md` now lists the
  buzzed connections (GPIO7/12/16/18/20/21 to FPC BUSY/RESET/D/C/CS/SCL/SDA,
  GPIO14/15 to DFL 10/12, GND with no named destination) and the Pi SPI1
  names where the continuity notes labeled GPIO18 as CE1 and GPIO20/21 as
  MISO.

- **Multi-select delete on Games**: Removing several history rows required
  a confirm and an auth round-trip per card. The Games screen now has
  checkboxes on each card, a sticky toolbar (select all / clear for the
  visible month, clear all, delete selected) when anything is checked,
  one confirm for the batch, and `POST /api/games/delete` so a single
  login covers the whole set. Selection is kept across month changes;
  legacy `POST /deletegame/<id>` remains for single-card delete.

- **Practice games are kept in Games, marked Practice**: a position set up from Positions, from the web Positions page, or with Set up position was played unsaved, so it could not be resumed, analysed or deleted afterwards and was gone after a restart. Practice games are now stored like any other game with a `practice` column on the game row (added to existing databases at startup), listed in Games with a Practice badge, and offer the same Resume, Analyze and Delete actions. A resumed practice game is still a practice game: BACK returns to Positions without a resign prompt.

- **A warning before an action pauses the game in progress**: every action that replaces the game on the board now says the current game will be paused and highlights Cancel -- choosing a position on the board, Players > Start Game or a Lichess lobby start with a game suspended behind the menu, PLAY after the players changed, New game from this position on the move list, and a chess app connecting mid-game ("New Game (pause current)"). The web confirmations for New game, Set up position, Play from here, Resume and the Lichess lobby say "pause" instead of "abandon" or "end". Cancel keeps the game; on the move list the clock resumes, and on a menu start the queued Lichess join and piece lift are dropped so they do not start the next game instead.

- **Centaur launch log in Original Centaur Troubleshooting**: Centaur's
  stdout/stderr were captured to `centaur.log` and only named from the
  Event Log ("See centaur.log for details"), so a board stuck on the
  handoff Loading splash needed SSH to read the crash text. Settings ->
  Original Centaur -> Troubleshooting now shows that log (selectable for
  copy or screenshot), with Refresh, an empty state before the first
  launch, and a note when only the tail of a large file is served. The
  System Event Log and this viewer share one auth/refresh shell
  (`LogViewerShell`).

- **Seven-segment digits on the e-paper chess clock**: Remaining time
  used the proportional TrueType face, so clock numbers looked unlike a
  physical chess clock and shifted as digits changed. Digit and colon
  times now stamp from a bundled 1-bit sheet (`clock_digits.bmp`,
  thirteen 16×24 cells trimmed to 12 px with a 2 px gap), matching the
  Centaur CLOCK_FONT layout. `FLAG` and long-form remainders (`N h M m`,
  days) still use TrueType. Compact timed layouts scale the glyphs to
  the section height. Regenerate with `scripts/make-clock-digits.py`.

- **A warning when the web app has no service worker**: an untrusted
  certificate lets the page load after the browser warning, but Chrome
  refuses to fetch the service worker, so an open tab never notices a new
  build and never says so. The right end of the status bar now shows a
  warning icon while that worker is missing, and the icon's label is "The
  service worker did not load." in the selected language, followed by the
  browser's own error. The same warning covers a script that fails while
  installing and an update check that cannot fetch the worker. A tab in
  that state still notices a new web build, because the check compares the
  build id in the `/events` snapshot with the page's own and does not
  depend on the worker.

- **HTTPS Certificate card: router DNS suffix and reissue**: the board's
  certificate covered only `<hostname>` and `<hostname>.local`, so a board
  reached by its router's DNS name (`chess.lan`, `chess.fritz.box`) failed
  the name check, and the only way to rotate the key was SSH. Settings ->
  System now has an HTTPS Certificate card listing the names the
  certificate covers, its SHA-256 fingerprint and expiry. An optional
  Router DNS suffix adds `<hostname>.<suffix>`; the field is prefilled
  with the `search`/`domain` entry from `/etc/resolv.conf` but nothing is
  added until the owner saves, because every name in the certificate is
  one the board's key can impersonate. Reissue certificate creates a new
  key and certificate. Both require a login and a confirmation that every
  device must install the certificate again, and both are refused while
  the board still bridges from the old root. The web process queues
  `set_router_suffix` or `reissue` in `config/tls-request.json` for the
  root TLS oneshot, which parses the suffix again before saving it to
  `ssl/router-suffix`; `POST /api/tls/router-suffix` and
  `POST /api/tls/reissue` answer once the new certificate is on disk (504
  after 30 s), and the page then opens the plain-HTTP install page, since
  this browser no longer trusts the board. `GET /api/tls/certificate`
  reports the card's data.

- **Shared engine defaults (HIARCS-style)**: Hash, Threads, and Move Overhead
  were labelled engine-wide but lived in each engine's ``[DEFAULT]`` and on
  every strength profile, so changing RAM on one rung did not apply to the
  others. Chess Engines now has one Shared engine defaults card (and an
  Engine defaults row on the board list). Every engine that advertises those
  options inherits them until it unchecks Use shared defaults in its profile
  editor. The Syzygy card gains Probe limit, Probe depth, and Honour 50-move
  rule; the shared folder still supplies ``SyzygyPath`` when tables are on.
  Strength, style, Ponder, and MultiPV stay per profile. An engine that does
  not advertise an option never receives it.

- **Optional 3–5-piece Syzygy tablebases**: Engines that advertise
  ``SyzygyPath`` (Stockfish from apt, Arasan) can probe a shared folder
  at ``/opt/universalchess/syzygy`` for perfect play in 5-piece-or-fewer
  endings. The files are not shipped. Chess Engines on the web (and
  Tablebases on the board engine list) can download the ~939 MB Lichess
  set, turn probing on, or remove the files. The control defaults off
  and states the cost: random disk I/O and hundreds of MB of RAM, which
  will thrash a Pi Zero / 512 MB board. A Pi 5 or CM5 with several GB of
  RAM is the intended host; the user can still install on a smaller
  board. Reckless and Zahak stay built without probing.

- **Display Sprites gains 3D, Fritz, and Modern**: The piece selector
  only shipped Default, Onebit, and Original Mods. Three COLORWAY
  sheets (`chesssprites_3D.png`, `chesssprites_fritz.png`,
  `chesssprites_modern.png`) contributed by Stefc07 on Discord now
  appear in Display > Board > Sprites on the board and the web;
  discovery already lists every `chesssprites_<id>` file in resources.

- **Edit profiles from Players and Original Centaur**: Engine profiles
  were edited only from Chess Engines, so choosing a profile on Players
  or Original Centaur had no path into that engine's editor except
  finding the engine card. Each Profile picker now has an Edit profiles
  link that opens the editor for that engine on the selected profile
  (`/settings/engines?engine=…&profile=…&from=players|centaur`). Back
  returns to Players or Original Centaur when that is where the visit
  started. Bookmarked editor URLs still work without `from`.

- **Swap Sides on Players, with each player titled by colour and side**:
  The colour at the near end was a Color row inside Player 1's detail on
  the board only, so the web could not set it, and the rows read Player 1
  and Player 2 (the web cards "White by default" / "Black by default")
  whatever was configured. The board's Players menu now lists the two
  players, Swap Sides, then Start NEW Game, and the web Players tab has the
  same control, labelled Near side, between the two cards. It sets which
  colour stands at the near end (the end with the display) and takes
  effect from the next game; each player keeps their side and plays the
  colour standing there. The rows and cards are titled "White · near side"
  and "Black · far side", the board rows' icons show each player's piece
  colour, and both follow a swap at once. The Color row is gone from
  Player 1's detail, and the Settings → Players summary no longer repeats
  the colour.

- **The engine waits, and says so, after its reply is taken back by hand**:
  A takeback asks no one to move, so after a human took back an engine's
  reply the engine did not play again, which lets the human take back their
  own move as well. Nothing showed that state: no light was lit, the engine
  had no move pending, and it played again only by accident, when a piece
  moved and put back ended a correction. The board now lights the human's
  own last move backwards, as the next takeback step, and the alert strip
  reads ENGINE WAITS / TICK TO PLAY in the device language. TICK asks the
  engine to move. Any request for the engine to move, a further takeback
  that leaves the human to move, or the pieces set to the opening ends the
  wait. The text replaces a CHECK or YOUR QUEEN alert while the engine waits,
  and ending the wait never hides an alert shown after it.

- **Lichess Lobby is a main-menu row, not a Players setting**: The lobby
  sat under Settings → Players, so starting an online game was behind
  the same list as local slot types, and Type still offered Lichess as
  a pairing that blocked Positions and made PLAY seek. Lichess Lobby
  now sits on the board main menu after PLAY (PLAY, Lichess, Original
  Centaur, then Positions and Settings as a pair). The web
  Settings tab strip places Lichess Lobby immediately before Original
  Centaur. Slots are Human, Engine, or Hand+Brain; leftover
  ``type=lichess`` is rewritten to Human on load. Online play starts
  from the lobby, which still substitutes Human vs Lichess at start
  without writing the slots.

- **E-paper main menu is Play, then Lichess and Original Centaur when they
  apply, then Positions and Settings as a pair**: Five full-width rows
  (PLAY, Positions, Lichess, Original Centaur, Settings) crowded the
  128px panel. The root menu is now PLAY, Lichess only when a token is
  saved, Original Centaur only when it is installed, and Positions next
  to Settings as half-width icon-only buttons. First-token setup stays on the
  web Lichess tab. UP/DOWN still visits each half of the pair.

- **Lichess lobby Clock lists only Board API clocks**: Seek New Game
  took the Game clock, so a 5+0 Blitz Game setting posted a seek Lichess
  rejected (`Invalid time control`) and nothing appeared in the lobby.
  The Lichess lobby now has a Clock row beside Rated: Rapid and Classical
  presets the Board API accepts, plus None for a correspondence seek
  (2 days per turn). PLAY, lobby Seek New Game, and the web card all
  read `game.lichess_clock`. The Game clock stays for local games.

- **Lichess lobby Color is White, Black, or Random**: Seek color came
  from the Players colour control, inverted when Lichess sat in slot 2,
  and a lobby Seek New Game with no Lichess slot posted random with no
  way to choose a side. The lobby now has a Color row under Clock.
  White posts white (the seeking account is the human after remap).
  PLAY, lobby Seek New Game, and the web card all read
  `game.lichess_color`. Player 1 Color is which colour sits at the e-paper
  end and is not posted.

- **Seek New Game opens Rated, Clock, Color, and Seek**: Those three
  settings sat on the lobby beside Ongoing Games, so posting a seek
  mixed with join and they could be changed without intending to seek.
  Seek New Game now opens a submenu with Rated, Clock, Color, and
  Seek. The lobby is Account, Ongoing Games, Challenges, then Seek New
  Game. The web card nests the same controls under that heading.

- **Lichess ongoing games show the position before Join**: Selecting a
  nowPlaying row started the stream immediately, so catch-up asked for a
  physical setup after the remote clock was already running. Ongoing Games
  now shows the diagram first; Join starts the game. The web lobby card
  shows a board preview and Join on each row. Seek New Game still seeks
  immediately.

- **Correspondence plies ask Confirm Move before they go to Lichess**: The
  website asks on every correspondence move; the board posted as soon as the
  piece landed, so a misdrop was already on the server. After the ply is on
  the board, the panel shows Confirm Move (checkmark, selected) and Cancel
  (X) as normal stacked rows. TICK on the check posts. BACK is the same as
  the X: it rewinds the ply and enters correction so the pieces can go back.
  Timed Lichess games still post immediately.

- **The board's System -> About is now Info, with the web card's details**:
  About showed Version, CPU, Memory, Storage and Uptime as icon buttons that
  looked selectable, did nothing when pressed, and spent a button's height on
  each reading; the host name and the hardware identity the web System
  Information card lists were absent. The row is renamed Info and opens a
  paged list of fields, each a small name over its value in bold: host name,
  version, CPU, memory and storage with totals, uptime, 1-minute load,
  device, OS, kernel, Wi-Fi/BT chip and
  firmware, BlueZ version, stack and advertising health, and the display's
  model, driver, resolution and status. Wireless and Bluetooth fields appear
  only on a board with that radio, as on the web card. Healthy statuses show
  one word; a patched BlueZ stack, an advertising fault or an unresponsive
  panel also shows its explanation. An unread value shows an em dash, an
  incomplete previous shutdown leads the readout instead of trailing it, and
  UP/DOWN page. Page breaks are measured in pixels, so a field moves whole to
  the next page instead of leaving its name at the foot of one page, and a
  value with no spaces (a firmware version, a package name) breaks at a `-`,
  `~` or `+` instead of running off the edge. The dialog's body now starts
  directly under the title rather than 33 blank rows below it, which the menu
  help tips share: a tip page holds 16 lines instead of 13 at the medium text
  size (19 instead of 16 small, 13 instead of 11 large).

- **The Wi-Fi screen and the web Wi-Fi card name the web address to open**:
  both showed the IP address but not what to type into a browser, and an IP
  changes with DHCP. A line under the IP now reads `http://<hostname>.local`
  for this board's own hostname, lowercased and spelled by the same function
  as the `{mdns_url}` in the catalog's help copy, so the two cannot disagree.
  On the web Connectivity page it is a link. The Wi-Fi status
  (`/api/connectivity/wifi/status` and the live status stream) carries it as
  `web_url`, which both surfaces show, and leaves it empty while the board has
  no IP address, since the URL cannot answer before then.

- **System Information shows the OS edition**: the card listed the kernel
  release but not whether the image was Raspberry Pi OS Lite or Desktop,
  or Armbian Server vs Desktop, so two boards with the same kernel looked
  identical. The collector reads `/etc/os-release` (pretty name and
  VARIANT), `/etc/rpi-issue` (the pi-gen Lite/Desktop/Full stage),
  installed desktop packages, and the systemd default target. Raspberry Pi
  OS 64-bit still identifies as Debian, so that pretty name is rewritten to
  Raspberry Pi OS with the version. A generic headless Debian is not
  labelled Lite. The Operating system row sits with Device and Kernel
  under Show details.

- **Original Centaur tab shows the imported app's display driver**: Direct
  Mode on a V1 PCB paints nothing because that original software speaks
  UC8151D on its own GPIO/SPI map, but Settings had no view of what the
  uploaded build actually uses. The tab now scans the imported Centaur
  tree (the `centaur` binary, bundled `spidev.so` / `RPi/_GPIO.so`, and
  any `.py` beside them) for panel class, controller family, SPI device
  or path template, GPIO numbering, and pin names or numbers. The scan
  runs when Show details is opened, so visiting the tab does not walk
  the uploaded binary. A different SD image updates the card; Universal
  Chess's own wiring and the translate shim are not used as stand-ins. Pin numbers come from
  readable ``EPAPER_RESET = 12`` assignments when a build still has
  them, or from ARM ``mov r0, #12`` next to a load of the pin name when
  Nuitka left that pairing. Official DGT Nuitka 0.6.5 interned the BCM
  integers as shared small ints with no static name pairing, so those
  uploads show the pin names and the "not stored as readable constants"
  note rather than invented 12/16/7/18. They are never filled in from
  Universal Chess's map.

- **Original Centaur tab shows GPIO/SPI used at runtime**: official DGT
  Nuitka builds do not store BCM pin numbers as readable constants, so
  the static scan above cannot list them. In Translate Mode the display
  shim now reports every GPIO line and ``/dev/spidev`` node that process
  actually opens; the gateway writes the set so the diagnostics card can
  show those numbers after Universal Chess restarts, with this build's pin
  names on the same line. A name is attached to a specific BCM pin only
  when that build stored the pairing; otherwise the names are listed
  beside the numbers rather than assigned from Universal Chess's map.
  Direct Mode does not load the shim and cannot record pins.

- **Display probe result is recorded in the Settings event log**: startup
  wrote the outcome only to the board log and `display_status.json`.
  Overlay missing, gpiochip/spidev permission errors, and other
  non-timeout init failures never appeared under Diagnostics, and a
  successful probe had no durable "which panel" line. Each boot now
  appends one `display` event: which controller initialized (UC8151D V2
  or SSD1680 V1), that no panel responded, or the init error that
  skipped the other driver.

- **Orange Pi boards are known to have onboard Wi-Fi and Bluetooth**: the
  model classifier only knew Raspberry Pi strings, so an Orange Pi fell through
  to the plain Pi Zero rule (which shares the word "zero") and was treated as
  having no radios at all. Both indicators reported the hardware absent and
  hid themselves, and the polling loop skipped the radios entirely. Orange Pi
  models are now classified as equipped, so the radios stay offered even if
  firmware fails to bind.

- **Orange Pi e-paper uses spi-gpio on the Centaur SPI1 header pins**:
  Hardware SPI overlays mux the wrong pads (SPI0 is onboard NOR, SPI1 is the
  Pi SPI0 header). With the 40-pin header soldered, live pinctrl on H618
  named the Centaur panel pins PI11/PC12/PH9/PI1 (gpiochip1 267/76/233/257)
  plus PI2/PI3/PI4 for MISO/SCLK/MOSI. The e-paper backend drives those
  lines through libgpiod, and postinst loads a spi-gpio user overlay on
  Orange Pi instead of `spidev0_0` / `spidev1_0`. The H616 overlay
  `compatible` list is H616/H618 (Zero 2W). H3/H5 40-pin boards (PC, One,
  Lite, Plus, Plus 2, Plus 2E, PC Plus, Prime, PC 2) load
  `uc-centaur-spi-gpio-h3`, which also enables UART3 on header 8/10
  (`/dev/ttyS3`); postinst adds `overlays=uart3` on those boards. Rockchip
  Orange Pi boards (4/5/3B/800) skip Allwinner `&pio` / `&ccu` phandles and
  do not load a spi-gpio overlay. SPI bus numbers stay un-hardcoded:
  userspace opens the master whose driver is spi-gpio.

- **Orange Pi chess UART follows the board profile**: The chess MCU link was
  hardcoded to `/dev/serial0`, a Raspberry Pi udev alias that Armbian does
  not create. SyncCentaur now opens the profile UART (`/dev/ttyS0` on H616
  Orange Pi, `/dev/ttyS3` on H3/H5 40-pin boards, `/dev/serial0` on a Pi)
  and refuses to guess when the profile has no UART: an unrecognized board
  fails with a named error rather than opening a device that is not the MCU.

- **Orange Pi USB Ethernet gadget uses the musb UDC, not dwc2**: The
  Connectivity USB gadget setting called `rpi-usb-gadget` and required a
  `dtoverlay=dwc2` line in `config.txt`. Armbian on Allwinner has neither; the
  H618 OTG controller is already `dr_mode=peripheral` with UDC
  `musb-hdrc.4.auto`, and `g_ether.ko` is in the kernel. Client now loads
  `g_ether` and persists it in `modules-load.d`, and writes a netplan DHCP
  stanza for `usb0` (stock Armbian only matches `e*`). Auto and Shared stay
  Pi-only: they need the vendor ICS switcher, NetworkManager, and dnsmasq,
  none of which this image has.

- **Orange Pi can run the 32-bit Centaur binary**: Raspberry Pi OS 64-bit
  kernels set `CONFIG_COMPAT=y`, so `libc6:armhf` is enough for the imported
  armhf `centaur` ELF. The Armbian sunxi64 kernel was measured with
  `# CONFIG_COMPAT is not set`, which leaves that binary as `Exec format
  error`. Centaur import now installs `qemu-user-static` (binfmt) on a host
  that cannot exec AArch32, and skips it on Pi OS 64-bit. Which host is which
  is decided by running the armhf loader `libc6:armhf` has just installed and
  looking for `ENOEXEC`, not by reading `CONFIG_COMPAT` out of
  `/proc/config.gz`: that file needs `CONFIG_IKCONFIG_PROC`, which Raspberry Pi
  OS does not enable, so a config-file check would answer "no COMPAT" on every
  Pi and pull qemu plus its binfmt handlers onto boards that never needed them.
  A host that still refuses AArch32 after the install now fails the import
  rather than reporting success on a board whose `centaur` cannot launch.
  Installing `qemu-user-static` is not itself enough on arm64. It registers
  its handlers through systemd-binfmt and ships a `/usr/lib/binfmt.d` entry
  for every architecture except `qemu-arm` and `qemu-aarch64`, the two the
  packaging treats as natively runnable. On the Orange Pi that left the
  package installed and every other architecture registered -- including
  big-endian `qemu-armeb`, which cannot run Centaur -- while `./centaur`
  still failed with `Exec format error`. Import now writes
  `/etc/binfmt.d/qemu-arm.conf` and reloads systemd-binfmt, so the handler
  is restored on every boot and survives a qemu upgrade. Raspberry Pi OS
  64-bit never reaches that path: the kernel already runs AArch32, so no
  handler is written even on a Pi that has the qemu package for other
  reasons, and native 32-bit execution is never routed through qemu. When
  that provisioning step fails, the import error now points at Settings >
  System and Check for OS updates (the control that refreshes apt indexes)
  instead of a generic network hint with no in-app next step.

- **Original DGT Stockfish as an engine**: the Stockfish build DGT shipped
  in 2018 (`engines/stockfish` in the imported Original Centaur) is now a
  catalog engine. It can be chosen on the Original Centaur card, for a
  player, and for Hand+Brain, so Centaur can keep its original play while
  every other engine stays selectable. Guillaume
  ([@Yogilours](https://github.com/Yogilours)) brought the original engine
  back for Original Centaur on a physical board, run with the Hash and
  MultiPV Centaur asks for, and shared the patch
  ([issue #9](https://github.com/adrian-dybwad/Universal-Chess/issues/9)). Importing Original Centaur adds it to
  the engine list. It is a link to the imported binary rather than a copy,
  so a re-import updates it, and uninstalling removes only the link. Until
  Original Centaur is imported, its card says to import it first. The engine
  proxy caps every other engine at Hash 16 MB; with this engine selected it
  passes the Hash 128 Centaur asks for, as the original software ran it on
  the same boards. Every engine gets the MultiPV Centaur sends for its level
  (see the Fixed entry on Centaur's hint). On 64-bit boards the import now
  also installs `libstdc++6:armhf`, the C++ runtime this binary links
  against; `centaur` itself does not need it, so the 32-bit runtime installed
  until now was not
  enough to start the engine. Installing the engine from the engine list runs
  the same runtime step, because a board imported before it got a link to a
  binary that failed with `libstdc++.so.6: cannot open shared object file`.
  The install then starts the engine once and removes the link again if it
  does not start, so the engine is never offered in a state where it cannot
  run. When the engine exits at startup, the Centaur engine proxy logs one
  error and ends the session with the engine's exit status, where it used to
  crash with a `BrokenPipeError` traceback, and the board returns to
  Universal Chess (see the Fixed entry on the launch splash).

- **Handing over to the original Centaur stops UC's own board polling**: once
  the binary could execute, every launch still bounced straight back to the
  menu. Centaur's startup handshake failed four times with `Initial PING:
  Command failed`, whereupon it powered itself off and exited 1. The handoff
  released the serial board, but nothing stopped the battery poller, which asks
  the controller for `DGT_SEND_BATTERY_INFO` every five seconds and simply
  reopens whatever now sits at the node. UC and Centaur were two masters on one
  board link, each consuming the replies the other was waiting for -- UC logging
  its own `Timeout for DGT_SEND_BATTERY_INFO` while Centaur's PING starved
  between them. Stopping the UC service by hand and running Centaur against the
  same UART produced no PING failure at all, which is what identified the
  poller. Polling is now stopped before either handoff mode launches Centaur,
  ahead of the best-effort factory-marker write so a marker failure cannot leave
  it running.

- **The translate-mode serial hold no longer deadlocks Centaur's handshake**:
  the hold keeps board bytes from reaching Centaur until the first translated
  frame is painted, guarding a race where a battery event reaches its T5D
  driver while the framebuffer is still None. It held the *first* chunk
  whatever it was, including the reply to Centaur's own startup handshake. On
  an emulated host that handshake is the first board traffic, so its reply sat
  in the hold, `doPing` failed four times, and Centaur powered itself off
  without ever painting the frame the hold was waiting for -- the paint could
  only happen after the handshake it was blocking. Widening the timeout cannot
  help and shortening it only trades one race for another; the hold now lifts
  as soon as Centaur transmits, since a reply to Centaur's own request is not
  the unsolicited chatter the gate exists for. Board chatter arriving before
  Centaur says anything is still held.

- **The display shim satisfies Centaur's SPI node on boards that lack it**:
  Centaur's panel driver opens `/dev/spidev1.0`, the second SPI controller,
  where the T5D sits on a Pi Zero. A board that drives its panel by bit-banging
  GPIO never creates that node, so the open returned ENOENT and Centaur died in
  `epaperT5D.__init__` with `FileNotFoundError` before drawing anything. The
  shim now substitutes for an absent `spidev` node exactly as it already does
  for a missing `/dev/gpiomem`, and reports success for the spidev config
  ioctls on it. Nothing is lost: in translate mode every SPI transfer is
  swallowed and forwarded to the gateway, so the node is a handle to hold open,
  not a bus to drive. Whether to substitute is decided per open by testing for
  the node, so a board whose panel really is on SPI keeps driving its own bus.

- **Leaving the original Centaur says so on the panel**: returning is not a quick
  swap. The restart settles for three seconds and Universal Chess needs roughly
  another fifteen to import and paint its startup splash, and across that whole
  gap the panel held Centaur's last frame with nothing to say the exit had
  registered -- on hardware that reads as the board having crashed and powered
  itself off, and was reported as exactly that. A "Returning..." splash is now
  painted the moment Centaur exits, before the restart is requested (afterwards
  would never render, since the restart kills the process that would draw it).
  Translate mode still owns the panel at that point, and e-ink holds an image
  with no power, so the splash stays up across the restart until the startup
  splash replaces it. Direct mode gave the panel away, so it takes the hardware
  back first through a new `Manager.reacquire_hardware()`, the counterpart of the
  release the handoff performs: it forces the next refresh to re-run the panel's
  `init()`, because the release settled the panel outside the scheduler and left
  its state saying the hardware was still open, so without that the refresh would
  write to a closed device. That re-acquire is best-effort, like the panel settle
  in the release -- an exception there would otherwise skip the restart and leave
  the unit stopped with a dead board, which is far worse than a missing message.
  The splash is not drawn when the Centaur binary is missing: nothing was handed
  over, nothing restarts, and the live menu must not be replaced by a message
  about a return that did not happen.

- **The way out of the original Centaur is now stated where it is needed**:
  holding BACK on the board exits Centaur, but nothing said so. The web page
  named only its own Return to Universal Chess button, so a user who closed the
  tab, or who walked up to the board without a phone, had no way to learn the
  gesture existed. The splash shown while Centaur starts now carries it, that
  being the last moment Universal Chess can address the panel before Centaur
  takes it over, and the web confirmation offers it alongside the button. Both
  say it only in translate mode. The gesture is implemented by the serial tap
  watching for a held BACK, and direct mode has no tap -- it hands the board port
  to Centaur outright -- so repeating the hint there would send a user to hold a
  button nothing is listening to, at a board that never answers, when the web tab
  was in fact their only way back. Direct mode therefore keeps the plain wording
  in both places. A test ties the button named in the message to the one the tap
  is configured to watch, so retargeting the gesture cannot silently leave the
  panel instructing users to hold a button that no longer exits.

- **Splash text now fits in every language**: the splash was laid out around
  English proportions and three translations had outgrown it. The French
  shutdown prompt "Appuyez sur [▶]" needs two lines, and the battery was drawn
  at a fixed offset below the message that assumed exactly one, so the charge
  reading had a line of text through it -- worse than no reading, because it
  stayed legible enough to be misread. The German byline wrapped to four lines
  in a band sized for three and the Dutch Centaur hint to six in a band holding
  five; word wrapping discards the lines it cannot place, so both simply lost
  their last line with nothing to indicate it. Behind all three, the message was
  built with a fixed height whatever was above or below it: a byline pushes it
  down 52px, and the status-bar variant is shorter still, so text was wrapped
  against room that did not exist and ran off the panel. The message is now
  given the space that actually remains, less what is drawn beneath it, and set
  with the same shrink-then-wrap fitting the game-over screen already used, so
  an over-long translation is set smaller rather than cut short. The battery
  follows the height the message really drew and is resolved at each read, so it
  still tracks a message replaced while the splash is up. English is unchanged,
  down to the battery sitting at the same pixel.

- **`measure_locale_fit.py` was measuring the wrong font**: the script that
  clears translated strings for the panel never registered a resource loader, so
  `get_font` fell back to PIL's default bitmap face -- which ignores the
  requested size and is about 10px against the 18pt asked for. Every string it
  has ever cleared was measured on a face roughly half the real one, which is
  how all three faults above passed review, and why the Dutch hint was reported
  as fitting on the night it was added. The loader is now registered before
  anything is measured, the band geometry is taken from the splash rather than
  restated (the copies had already drifted), and strings are measured through
  the widget's own fitted layout so the verdict is what the panel does,
  including reporting when a string was rescued by shrinking. A test renders
  every shipped locale with the bundled font and asserts the message stays clear
  of the battery, the battery stack stays on the panel, and no line of the
  byline or the hint is dropped -- the check that would have caught all three,
  and which fails without this fix.

- **Counted strings in the web app fell back to English**: the test holding the
  translation bundles to one key set compared them key for key, which for a
  counted string means demanding English's plural shape -- `_one` and `_other`
  and nothing else -- of every language. How many plural forms a counted string
  needs is a property of the language, not of the language it was written in:
  i18next asks CLDR for the category of the count and reads the key for that
  category, so any form English does not distinguish had no key to find and fell
  through to English. Spanish and French were mildly affected, both splitting off
  a category at exactly a million, which none of the seven counted strings here
  reaches. Polish was affected at every count: it distinguishes 1 from the 2-4
  band from 5-and-up, so a Polish page read "3 positions" and "12 packages can be
  upgraded" in the middle of Polish prose, and only a count of exactly 1 came out
  Polish. Nothing about the bundles looked wrong, because the bundles matched --
  which is why the parity test could not see it and reported them clean. The
  parity check now compares counted strings by their base key and asks
  `Intl.PluralRules` -- the same CLDR data i18next consults -- which forms each
  language owes, and a second test renders every counted string in every shipped
  language at a count from each of its categories and requires the result to come
  from that language's own bundle rather than any fallback. The Polish forms are
  spelt out in the test as well, since a check that selects the category the same
  way i18next does would still pass with `_few` and `_many` written into each
  other's slots.

- **The BlueZ self-heal runs only on a Raspberry Pi**: the workaround targets
  a BCM43430 firmware fault and was gated on nothing more than the presence of
  an hci device. Orange Pi carries a uwe5622, an unrelated part the workaround
  cannot help, so installing rebuilt BlueZ against a chipset that never had
  the bug. Boards other than a Raspberry Pi now skip it.

- **The package installs on Armbian instead of aborting**: the .deb
  hard-depended on `python3-rpi.gpio` (Pi BCM GPIO) and the postinst wrote
  `dtoverlay=spi1-1cs` into a `config.txt` that does not exist there, which
  under `set -e` left the package unpacked but unconfigured -- as did
  `usermod` exit 6 for Pi-only groups such as `kmem`. `Depends` now accepts
  `python3-libgpiod` as an alternative, Pi `config.txt` overlays are skipped
  when the file is absent, and absent groups no longer fail the configure.
  On Armbian or Orange Pi OS the postinst sets `console=none` /
  `extraargs=console=tty1` in `armbianEnv.txt` or `orangepiEnv.txt`, because
  this image's `boot.cmd` otherwise keeps ttyS0 on the kernel cmdline and a
  getty holds the chess UART.

- **Lichess Lobby on the web**: Settings → Players showed a credentials card
  (add/delete logins) under the name Lichess Settings, while the board lobby
  was Account, Ongoing Games, Challenges, and New Game. The Players card is
  now that same hierarchy, labelled Lichess Lobby on both surfaces. Account
  binds the Lichess slot (Accounts last, nested, for add/delete). Ongoing and
  Challenges list the live games for the bound login; selecting one, or New
  Game, starts it on the board through the same join the e-paper lobby uses.

- **Display > Text Size on more of the board UI**: The setting previously
  scaled only the coach statement and the analysis move list. It now also
  scales game-over and setup-status copy, chess-clock labels and names, the
  help dialog, info overlays, and icon menus. Large raises the menu's
  minimum row height so dense lists show fewer, taller buttons, and labels
  on a tall button wrap into the extra space instead of clipping. Medium
  remains the identity scale, so existing layouts are unchanged until the
  setting is moved. The Text Size picker still previews Small/Medium/Large
  at 13/16/20 rather than scaling those preview sizes a second time. Its help
  named only the coach text and the move list, which had been the whole of it,
  and now names everything the setting reaches.

- **Windows ``make-centaur-image.ps1`` wrote the archive to System32**: an
  elevated PowerShell session often has the .NET process working directory at
  ``C:\Windows\System32`` while ``$PWD`` is the caller's folder. A relative
  ``-Output`` (the default ``centaur-sd.img.gz``) was passed to
  ``System.IO.FileStream``, which created the file under System32, then
  ``Get-Item`` looked under ``$PWD`` and failed. The script now resolves
  ``-Output`` once with PowerShell's location API before any imaging, so the
  write and the size check agree; absolute paths are unchanged.

- **Windows PowerShell troubleshooting on Original Centaur**: Importing from an
  SD card on Windows is blocked by two PowerShell errors that the download
  buttons did not mention: the shell refuses a bare `make-centaur-image.ps1` in
  the current folder, then refuses the `.\` form because the script is not
  digitally signed. Settings -> Original Centaur now has a collapsed
  Troubleshooting card with those two errors and the three remedies (one-run
  Bypass, Unblock-File for a downloaded script, and CurrentUser RemoteSigned),
  plus the Administrator requirement. The card stays on the tab after Centaur is
  installed, so a re-image does not bury the help inside Re-import.

- **Operating system updates in Settings**: The Software Updates card could
  install Universal Chess from GitHub, but Raspberry Pi OS packages (kernel,
  firmware, libraries) still needed an SSH session and
  `sudo apt update && sudo apt upgrade -y`. Settings -> System -> Software
  Updates now has an Operating system subsection: Check for OS updates counts
  upgradable packages, Update operating system runs the upgrade, and Reboot now
  appears when the OS says a reboot is required. Universal Chess itself stays
  on the GitHub updater above; the OS path holds that package only for the
  duration of `apt-get upgrade` so the two cannot fight. Privileged work goes
  through the pinned `uc-os-upgrade` helper (passwordless sudo grant, same
  pattern as the clock helpers) in a transient systemd unit so an upgrade that
  restarts the web service cannot kill apt. The board menu is unchanged.

- **USB Ethernet gadget mode in Connectivity settings**: Boards prepared with
  `enable_usb_gadget.py` (or an equivalent boot edit) had no in-app control for
  Off / Auto / Client / Shared, and nothing showed whether the live OS state
  matched the preference or still needed a reboot. Settings -> Connectivity now
  carries a USB Gadget control (after Bluetooth, before Chromecast -- the same
  catalog node on the board's Connectivity menu): on the web, the modes are
  radios with always-visible descriptions that name this board's own
  `http://<hostname>.local/` URL (and `http://10.12.194.1/` in Shared), warn that
  Shared can interrupt the host computer's normal Wi-Fi or Ethernet while the
  cable is connected (and that the board will share its own Wi-Fi internet with
  the computer when it has one), and note that Client needs Internet Sharing /
  ICS. Off mentions reaching the board over Wi-Fi or Ethernet only when the board
  actually has Wi-Fi (a plain Pi Zero without a dongle does not). A status
  readout under the radios reports desired vs live, whether boot still loads the
  gadget stack, whether they match, and when a reboot is required. Changing mode
  while connected over USB can drop the session; the web page asks for
  confirmation first. Privileged apply goes through the pinned
  `uc-usb-gadget-admin` helper (passwordless sudo grant, same pattern as the
  clock helpers). A board with no stored preference that is boot-prepared seeds
  desired to Client so the control does not read Off on a card the setup script
  prepared. When a reboot is still required for the preference to finish
  applying, the status readout offers a Reboot now button (same
  `/api/system/reboot` path as System -> Power).   Selecting Client or Shared pins
  the matching NetworkManager profile and disables the vendor ICS auto-switcher:
  stock `rpi-usb-gadget on` brings Shared up with Shared autoconnect, so without
  that pin a Client preference returned as Shared after reboot whenever the host
  was not offering ICS. Current packages also have no `shared` verb; Shared is
  applied the same pin path after `on -f`. Client/Shared apply also keeps the
  stock ``netplan-eth0`` profile off ``usb0``: that connection ships with
  ``match: {}`` (any ethernet), and on boards with no ``eth0`` (only ``usb0`` +
  Wi‑Fi) it claims the gadget as a DHCP *client*, fighting Shared (Pi as DHCP
  *server*) and leaving the host on a self-assigned address with an empty
  dnsmasq lease file.   With no ``eth0`` the profile is moved aside; with ``eth0``
  it is restricted to that name. Either way the original is kept beside it so Off
  can put the board back. ``netplan apply`` is avoided (it can hang and
  drop Wi‑Fi). Client/Shared also write early ``modules-load=dwc2,g_ether`` on
  the kernel cmdline (takes effect on the next reboot), so the gadget is armed
  before userspace starts and a host already plugged in at boot enumerates on
  its first try; the vendor tool's ``modules-load.d`` binds later than that.
  The gadget is armed once at boot and left alone from then on -- nothing
  reloads or rebinds the driver, and nothing needs to detect the cable, because
  an armed device enumerates whenever it is inserted. Client/Shared also need
  ``usb0`` under NetworkManager's control: NetworkManager's stock udev rule
  marks every gadget interface unmanaged, so the package ships a ``conf.d``
  drop-in claiming ``usb0``, without which the cable enumerates but the pinned
  profile never activates and the link never gets an address. Shared's fixed
  ``10.12.194.1`` no longer forces Link=Connected when the UDC is not attached.
  The Shared status readout reports the USB dnsmasq lease count so
  an idle server is visible. Shared-mode help now says that on macOS the
  per-device Internet Sharing switch for the USB gadget must be off as well
  as the master Sharing switch (leaving the gadget checked keeps
  ``bridge100`` / ``192.168.2.1`` and a self-assigned host address). Prepared detection accepts
  `/etc/modules-load.d/usb-gadget.conf` (what current `on` writes) in addition
  to cmdline `g_ether`, so a working gadget is not stuck offering Reboot forever.
  Web and board startup re-apply the stored preference when live disagrees, and
  the status readout polls every 10s (and on tab focus) while clearing stale rows
  if the board is unreachable during a reboot. After Off, ``rpi-usb-gadget``
  clears boot markers immediately but ``usb0``/``g_ether`` linger until reboot;
  the status no longer mis-labels that leftover as Client, and Reboot now stays
  offered until the netdev is gone. Turning Client/Shared back on after Off
  writes boot markers immediately while ``usb0`` is still absent; Reboot now is
  offered in that window too (vendor ``on`` itself says reboot to apply). An
  idle ``usb0`` with Client/Shared NM profiles still present (host not attached
  yet) reports Live Client rather than Off, so Match is not a false failure
  while waiting for the cable or Internet Sharing. The status readout also
  shows Host link (UDC attached / not attached / none) so a Matching Client
  with no cable is visible without looking like a mode failure. On the board
  e-paper USB Gadget select, the selected radio shows Connected or Disconnected
  (and the usb0 IPv4 when present). An address on usb0 always counts as
  Connected -- never Disconnected or ``No host`` beside an IP the session is
  using. The web status readout uses the same Connected/Disconnected wording
  and shows the Address (usb0 IPv4). Online
  account management moved
  from Connectivity to Players so credentials sit next to the account picker
  that uses them.

- **Auto USB gadget mode**: Client and Shared each require the user to know what
  the host computer is doing -- Client needs Internet Sharing on, Shared needs it
  off -- and the wrong choice looks like a broken cable. The USB Gadget control
  now offers Auto as well, which hands the link back to Raspberry Pi's
  `rpi-usb-gadget-ics.service`: it takes Client while the host offers a network
  over the cable and Shared when it does not, changing over as that changes. The
  board is reachable by name in either case, and at `http://10.12.194.1/` while
  it is in Shared. Auto is not the default and its description says why: the mode
  can change on its own, and each switch to Shared can interrupt the host
  computer's normal Wi-Fi or Ethernet. Applying Auto enables that unit and
  restores the autoconnect a fresh `rpi-usb-gadget on -f` leaves, undoing both
  halves of a Client/Shared apply -- enabling the unit while leaving a profile
  pinned against it is neither mode. Auto moves no connection itself, so
  selecting it cannot drop the USB session the user is most likely browsing over.
  Because `usb0` can only ever report a concrete mode, Auto's status reads as the
  mode the switcher currently holds plus whether that switcher is enabled, and
  Auto counts as matching for either Client or Shared. A board whose switcher is
  disabled is pinned rather than switching, so Auto reports Match No there and
  startup re-applies it; conversely a Client or Shared preference found with the
  switcher still enabled reports Match No, since the unit can move it at any
  moment. A switcher state that cannot be read stays Unknown and never
  contradicts an otherwise healthy mode. A boot-prepared board with no stored
  preference and the switcher still enabled -- what `enable_usb_gadget.py --auto`
  leaves -- now seeds Auto instead of Client, so the control matches the card.

- Applying a USB gadget mode no longer risks the board's ability to boot, and Off
  now reverses everything the other modes changed. The kernel command line is the
  one file in this feature whose corruption is unrecoverable without a card
  reader: a truncated `cmdline.txt` has no `root=` and does not boot, and this
  board is normally turned off by cutting its power. That edit is now written to a
  temp file and renamed over the original, so the old contents stay readable until
  the new ones are complete on disk; it is read back and checked afterwards, and
  restored from memory if what landed is not a single line naming a root device.
  A command line that is already blank, multi-line, or missing `root=` is refused
  rather than edited, so a file broken by something else is not overwritten with a
  second broken generation. It also extends an existing `modules-load=` parameter
  in place instead of appending a second one, matching what
  `tools/sd-card-setup` writes -- which occurrence of a repeated parameter wins is
  up to whoever reads it, and a board should not depend on that. Off now removes
  those two modules from the command line, keeping any others the parameter lists,
  and restores the `netplan-eth0` profile the on-modes moved aside: a mode setting
  that keeps boot-time edits after the user turns the feature off is one they
  cannot actually turn off. The Shared lease count is read through the same
  privileged helper as the mode changes instead of making NetworkManager's state
  directory world-traversable, which had exposed that directory to every local
  user to save one privileged read; boards that took that widening have it undone
  on the next mode change. The file edits moved out of the shell helper into
  `uc-usb-gadget-files.py` beside it, where they are linted and tested directly,
  including the failure paths (a full or read-only `/boot`, a write that verifies
  wrong) which previously could not be reached from a test at all.

- The USB Gadget help now says which socket the cable goes into: the Raspberry Pi
  Zero's own USB data port, inside the chess board, not the Centaur's charging
  port. The charging port is the only socket an owner can see, and it carries no
  data, so a correctly configured board looked broken -- the mode applied, the
  status card said Disconnected, and nothing on either surface said the cable was
  in the wrong place. Every mode in the control depends on that cable, so the
  requirement sits at the top of the widget, where it is read before the choice
  is made. The help now also says which end of the cable to reconnect. Measured
  on a Centaur board, unplugging and plugging back in restores the link at the
  Pi's own micro-USB socket and at a USB-A joint, but not at the host computer's
  USB-C port, which can leave that computer seeing no device at all. Nothing on
  the board can repair that -- the gadget is armed once at boot and never rebound,
  since rebinding a live controller wedges it until the power is cut, and only the
  host can begin enumeration -- so the help names the end that works.

- The USB gadget now introduces itself to the host computer as "Universal Chess
  USB Gadget". The product string in the gadget's USB descriptor is the only name
  a user ever sees for this connection -- macOS shows it as the hardware port in
  Network settings and as the entry in the Internet Sharing list, which is the
  list Shared mode's own instructions send them to -- and the Pi kernel compiles
  in "Raspberry Pi USB Gadget", which names the board rather than the product and
  matches nothing the app says. The package and `enable_usb_gadget.py` both write
  a `modprobe.d` drop-in setting `g_ether`'s `iProduct`; the module is loaded from
  userspace, so modprobe reads it. Only the string changes: the USB vendor and
  product IDs belong to Raspberry Pi and are left alone, since claiming an ID we
  do not hold would misidentify the device to every host. The name takes effect at
  the next boot -- nothing reloads `g_ether` to apply it sooner, because unloading
  it with a host attached wedges the controller. On a host that has already seen
  the board, the renamed device appears as a new interface, so an existing
  Internet Sharing selection has to be made once more against the new name.

- Help text on the board is now paged instead of being cut off. The HELP dialog
  drew wrapped lines from the top of the panel with no limit, so a tip longer
  than the thirteen lines it holds ran over the "Press any button" line and then
  off the bottom of the screen, where it was clipped without a mark -- the reader
  saw a tip that stopped mid-sentence and nothing said there was more. The USB
  Gadget mode descriptions are the texts that exposed it: Shared is 25 wrapped
  lines and Auto 23. Tips are now split into pages that fit the panel, with a
  "Page N of X" footer; UP and DOWN turn the page and any other button closes,
  the same keys and the same wrap-around used by the menu, the keyboard layouts
  and the analysis pages. The idle timeout that returns an unattended board to
  the menu now restarts on each page turn, since measured from when the dialog
  opened it would close mid-read on the second page. A tip that fits on one page
  is unchanged: no footer, and any button closes it. The wrap, the page split,
  the page cursor and the footer are one widget shared with the coach statement
  panel, which pages the same way on OK -- previously each panel had its own
  copy of that logic, and only one of them had it at all.

- Long-press OK on a highlighted move in the live move list offers taking the
  game back to that position, or starting a new recorded game from it. Short OK
  is unchanged (pages a coach statement, or forces a full refresh). Holding OK
  for a second while a played move is selected opens Take back to this position
  (undo every later move; the pieces are then guided back) and New game from
  this position (copies the moves through that ply into a fresh recorded game;
  the current game stays in history to resume later). Take back is unavailable
  when the highlighted move is already the last one, or when the opponent cannot
  take back (Lichess). A long-press OK anywhere else still cancels the press the
  way the other keys do.

- Shared mode's instructions now quote the gadget's name rather than describing
  it, so the switch to turn off in macOS's Internet Sharing list can be found by
  reading them.

- On the web, the USB Gadget card no longer prints its own title twice. The card
  heading and the control inside it both took the catalog node's label, so
  "USB Gadget" appeared on consecutive lines; the control is now labelled Gadget
  Mode, which also gives the radio group an accessible name that describes what
  it sets rather than repeating the heading. The board's menu is unaffected --
  it has never shown both.

- **Turkish UI**: Türkçe is now offered in Settings > Language and translates the
  board menus, e-paper widgets, and the web app. Like Dutch, Polish and Italian,
  Turkish was not already on the list, so adding it meant registering the locale
  itself -- the supported set, the selector label, and the plain-English name the
  AI coach is instructed with -- as well as writing all three bundles: the 338
  board strings, the menu-catalog overlay, and the 983-key web bundle. It sits
  after Italian at the end of the selector, on the same basis: it is an original
  DGT Centaur firmware language that is not in the ten most-spoken the list
  opens with. With Turkish, every language the original Centaur firmware offered
  now has a full Universal Chess UI.
  - The copy is informal (sen, not siz), matching Lichess's own Turkish interface
    and Turkish consumer software, and uses the chess vocabulary a player
    expects: vezir for the queen, fil for the bishop, at for the knight, kale,
    piyon, şah, mat, pat and beraberlik.
  - Colour labels are nominative Beyaz/Siyah, so the Lichess start message and
    the king-lift resign prompt name the side rather than governing the colour.
    Counted seconds on the board use the `s` symbol, because the board's own
    `t()` has no plural mechanism. The web counted strings use `_one` and
    `_other`, which is the pair CLDR assigns Turkish.
  - RESUME on the Play tile reads DEVAM. The tile's help quotes the word the tile
    shows. Rated Lichess games are labelled Reytingli.
  - Lengths were measured through the widgets that draw them:
    `scripts/measure_locale_fit.py` reported four board strings that fit in
    English and not in Turkish. All four stay at 17pt, because the expected words
    (doğrulanamadı, durdurulamadı, desteklenmiyor) are a single unbreakable stem
    wider than the column at 18pt, and shrinking loses nothing. The bundled font
    draws ı and İ. The splash tagline is the proverb the English byline inverts:
    "Hediyenin atına bakılmaz".
  - The exemption list recording which catalog strings need no translation was
    re-read against Turkish: `min` stays exempt, Chicago, Denver, Auckland and
    UTC stay exempt because they are spelt the same, while the cities Turkish
    renames (London becomes Londra, Moscow Moskova, Kolkata Kalküta, Shanghai
    Şanghay, Sydney Sidney) are translated like any other string.

- **Russian UI**: Русский was already offered in Settings > Language -- it sits
  in the ten most-spoken the selector opens with, so the AI coach could write
  Russian -- but the board menus, e-paper widgets, and the web app stayed English.
  The three bundles now ship: the 338 board strings, the menu-catalog overlay,
  and the 983-key web bundle. The selector itself is unchanged.
  - The copy is informal (ты, not Вы), matching Lichess's own Russian interface
    and Russian consumer software, and uses the chess vocabulary a player
    expects: ферзь for the queen (not королева), слон, конь, ладья, пешка, шах,
    мат, пат and ничья.
  - Russian inflects in four CLDR bands, the same count Polish needs. The seven
    counted web strings now carry `_one`, `_few`, `_many` and `_other`, so
    "1 позиция", "3 позиции" and "5 позиций" each read correctly, a 21 takes the
    singular again, and a fraction takes the genitive singular. Colour labels are
    nominative Белые/Чёрные, so the Lichess start message and the king-lift
    resign prompt name the side ("Твой цвет: Белые") rather than governing the
    colour. Counted seconds on the board use the `s` symbol, because the board's
    own `t()` has no plural mechanism.
  - RESUME on the Play tile reads ДАЛЕЕ, the short word that fits the 32pt slot
    the way German WEITER does; ПРОДОЛЖИТЬ would have to shrink. The tile's help
    quotes the word the tile shows. Rated Lichess games are labelled Рейтинговая.
  - Lengths were measured through the widgets that draw them:
    `scripts/measure_locale_fit.py` reported sixteen board strings that fit in
    English and not in Russian. Eleven were reworded to fit at full size
    (Соединение, Запускаю, Продолжаю, Чиню рассылку, Неверный токен API, and
    similar). Five stay at 17pt because the word a Russian reader expects does
    not fit at 18pt: `lichess.seek.casual` keeps товарищеская, `setup.mode_title`
    keeps РЕЖИМ РАССТАНОВКИ, the two promotion-position titles keep превращение,
    and opposite-bishop draws keep разнопольные слоны. The bundled font draws
    Cyrillic, and the splash tagline is the proverb the English byline inverts:
    "Дарёному коню в зубы не смотрят".
  - The exemption list recording which catalog strings need no translation was
    re-read against Russian: `min` and UTC stay exempt, while every city Russian
    respells in Cyrillic (London Лондон, Chicago Чикаго, São Paulo Сан-Паулу,
    Auckland Окленд) is translated in the overlay.

- **Italian UI**: Italiano is now offered in Settings > Language and translates the
  board menus, e-paper widgets, and the web app. Like Dutch and Polish, Italian
  was not already on the list, so adding it meant registering the locale itself
  -- the supported set, the selector label, and the plain-English name the AI
  coach is instructed with -- as well as writing all three bundles: the 338 board
  strings, the menu-catalog overlay, and the 983-key web bundle. It sits after
  Polish at the end of the selector, on the same basis: it is an original DGT
  Centaur firmware language that is not in the ten most-spoken the list opens
  with.
  - The copy is informal (tu, not Lei), matching Lichess's own Italian interface
    and Italian consumer software, and uses the chess vocabulary a player
    expects: donna for the queen, alfiere for the bishop, cavallo for the knight,
    pedone, scacco, scacco matto, stallo and patta.
  - Italian, like Spanish and French, distinguishes a CLDR `many` form at exactly
    a million. The seven counted web strings carry that form as well as `_one`
    and `_other`, so a count of 1 000 000 stays Italian instead of falling
    through to English.
  - Colour labels are nominative Bianchi/Neri, so the Lichess start message and
    the king-lift resign prompt name the side ("Colore: Bianchi") rather than
    governing the colour. Counted seconds on the board use the `s` symbol,
    because the board's own `t()` has no plural mechanism.
  - RESUME on the Play tile reads CONTINUA. The tile's help quotes the word the
    tile shows. Rated Lichess games are labelled Valida.
  - Lengths were measured through the widgets that draw them:
    `scripts/measure_locale_fit.py` reported ten board strings that fit in
    English and not in Italian. Eight were reworded to fit at full size (informal
    verbs such as Attendo and Disconnetto, Scollegamento fallito, Nuova versione,
    Installazione in corso). Two stay slightly smaller: `update.checking` keeps
    "Cerco aggiornamenti..." at 16pt because that is the word an Italian reader
    expects for looking up updates, and `setup.mode_title` keeps PREPARAZIONE at
    17pt. The bundled font draws Italian, and the splash tagline is the proverb
    the English byline inverts: "A caval donato non si guarda in bocca".
  - The exemption list recording which catalog strings need no translation was
    re-read against Italian: `min` stays exempt, and Chicago, Denver, Auckland
    and UTC stay exempt because they are spelt the same, while the cities Italian
    renames (London becomes Londra, Paris Parigi, Moscow Mosca, Kolkata Calcutta,
    São Paulo San Paolo) are translated like any other string.

- **Polish UI**: Polski is now offered in Settings > Language and translates the
  board menus, e-paper widgets, and the web app. Like Dutch, Polish was not
  already on the list, so adding it meant registering the locale itself -- the
  supported set, the selector label, and the plain-English name the AI coach is
  instructed with -- as well as writing all three bundles: the 338 board strings,
  the menu-catalog overlay, and the 981-key web bundle. It sits after Dutch at
  the end of the selector, on the same basis: neither language is in the ten
  most-spoken the list opens with.
  - The copy is informal (ty, not Pan/Pani), matching Lichess's own Polish
    interface and Polish consumer software, and uses the chess vocabulary a
    Polish player expects: hetman for the queen, goniec for the bishop, skoczek
    for the knight, bierki for the pieces, remis, pat and szach mat.
  - Polish inflects where none of the languages before it did, and two board
    strings substitute a colour label that is fixed in the nominative ("Białe"),
    which no Polish verb governs. Rather than ship broken grammar, the Lichess
    start message and the king-lift resign prompt label the side instead of
    governing it ("Twój kolor: Białe"). Counted seconds on the board use the `s`
    symbol, because the board's own `t()` is a flat key lookup with no plural
    mechanism at all, so there is nowhere to put the three endings Polish needs
    for 1, for 2-4 and for 5 or more.
  - The web app does have a plural mechanism, and Polish is the first shipped
    language to need more of it than English: four forms where English has two.
    The seven counted strings now carry all four, so "1 pozycja", "3 pozycje"
    and "5 pozycji" each read correctly, and a fraction takes the genitive
    singular the same way a Polish reader writes "1,5 pozycji". Package counts
    were reordered to "Można zaktualizować {{count}} pakiety", which is where a
    Polish sentence puts the verb.
  - RESUME on the Play tile reads WZNÓW. It sets at 29pt in the tile's 32pt slot,
    which is what English RESUME already does at 30pt, so the accurate word was
    kept rather than traded for a shorter, vaguer one; KONTYNUUJ would have been
    shrunk to 20pt, much as FORTSETZEN is to 19pt. The tile's help quotes the
    word the tile shows.
  - Lengths were measured rather than judged by eye, through the widgets that
    draw them: `scripts/measure_locale_fit.py` reported five board strings that
    fit in English and not in Polish, four of which were changed to fit at full
    size and read at least as well. The fifth, `splash.starting`, keeps
    "Uruchamianie..." at 16pt, because the alternative that fits at 18pt is not
    the word a Polish reader expects for a system starting, and shrinking loses
    nothing. The bundled font draws all eighteen characters Polish adds, and the
    „...” quotes its typography uses.
  - The exemption list recording which catalog strings need no translation was
    re-read against Polish rather than inherited: `min` stays exempt because it
    is the SI symbol for minute in Polish too, and the four place names spelt
    identically stay exempt, while the cities Polish renames (Moscow becomes
    Moskwa, London Londyn, Kolkata Kalkuta) are translated like any other string.

- **Dutch UI**: Nederlands is now offered in Settings > Language and translates
  the board menus, e-paper widgets, and the web app. Unlike the four languages
  before it, Dutch was not already on the list: the selector held the ten
  most-spoken languages, so adding it meant registering the locale itself --
  the supported set, the selector label, and the plain-English name the AI coach
  is instructed with -- as well as writing the three bundles. It sits after the
  other ten because it is there on a different basis: the hardware is a DGT
  board, made in the Netherlands, so its home market reads Dutch.
  - The copy is informal (je, not u), matching how Dutch consumer products and
    Lichess's own Dutch interface address the reader.
  - Lengths were measured rather than judged by eye: every string was rendered
    through the widget that draws it, at the panel's real 120-pixel column, and
    compared against the English it replaces. `scripts/measure_locale_fit.py`
    keeps that check available for the next language. The board's font already
    draws every character Dutch adds.
  - RESUME on the Play tile reads VERDER rather than the literal HERVATTEN,
    which measured too wide for the tile at full size and would have been shrunk
    to fit; the tile's help quotes the word the tile actually shows.

- **German UI**: Selecting Deutsch now translates the board menus, e-paper
  widgets, and the web app. Deutsch was already in the language selector and the
  coach already wrote in German, but no UI bundle existed, so the board itself
  stayed English. All three bundles now ship a complete German set -- the board
  strings, the menu-catalog overlay, and the web app -- and the SPA treats `de`
  as a supported locale so it follows the device.
  - German runs about a third longer than English, and the panel is 128 pixels
    wide, so the copy was measured through the widgets that draw it rather than
    written to length by eye. One string overflowed and was reworded; the rest
    fit, including the game-over headline at every Display > Text Size.
  - The German uses the chess vocabulary a German player expects (Partie, Zug,
    Remis, Schachmatt, Dame and Springer) and Lichess's own German wording for
    the lobby (Gewertet, Herausforderung, Konto), so the board reads like the
    site it connects to.
  - The exemption list that records which catalog strings need no translation
    was re-read against German rather than inherited: the time controls stay
    exempt because `min` is the SI symbol for minute in German too, while the
    time zones German renames (Moscow becomes Moskau) are translated like any
    other string.

- **French UI**: Selecting Français now translates the board menus, e-paper
  widgets, and the web app, not only the AI coach's remarks. English and Spanish
  already shipped translation bundles; French was listed in the language selector
  (the coach can write in any listed language from a name) but had no UI overlay,
  so the menus, splash, game-over screen, and web chrome stayed English. The
  board string bundle, the menu-catalog overlay, and the web i18n bundle now
  ship a complete French set, and the web app treats `fr` as a supported locale
  so the SPA follows the device instead of falling back to English.

- **Prebuilt engines, published with their licenses and source**: every
  version tag, beside the app release, and any manual run of the Build Engines
  workflow builds the engines for arm64 and armhf from that commit and
  publishes them to a prerelease of its own, `engines-<run number>`, which a
  board's installer downloads instead of compiling for up to an hour. Each
  `engines-<arch>.tar.gz` carries every engine's license files and a
  `SOURCE.txt` naming the upstream repository and commit, and the same release
  carries each binary's corresponding source, the tree as compiled with the
  scripts that built it, as `<engine>-<arch>-source.tar.gz`. Each archive is
  compiled for the oldest board CPU it serves, ARMv8-A for arm64 and ARMv7-A
  with NEON for armhf: the build runs under QEMU, whose `/proc/cpuinfo`
  describes the host, so the `-march=native` that several makefiles and lc0's
  meson build ask for is replaced with those flags; left alone it built
  Koivisto for armhf without NEON, which failed to compile. An engine missing
  its license, its source, a library a board has, or a UCI answer when run
  under QEMU's model of that CPU (Cortex-A53 for arm64, Cortex-A7 for armhf)
  is left out and builds on the board. The release also carries
  `SHA256SUMS.txt`, listing every asset's digest, signed with the same key as
  the app releases, and a board extracts an archive only after `sqv` verifies
  that signature against the keyring the package ships and the archive's
  digest matches; a release without it is passed over, and an archive that
  does not match builds from source, since its binaries run on the board.
  Koivisto, patched for ARMv7, says so in its
  `SOURCE.txt` and in the files changed. Berserk and Reckless are not
  published: each embeds a network from a repository that states no license.
  The workflow used to run on every published release and upload archives
  with neither licenses nor sources to a fixed `engines-latest` release; none
  had been published. A failed step in an engine's recipe now fails that
  engine: the build ran each recipe as `if ( set -e; ... )`, where bash
  ignores `set -e`, so only a recipe's last command decided.

- **A prebuilt engine is installed with its license notices**: installing an
  engine from a release's `engines-<arch>.tar.gz` also installs the license
  texts and the address of the source that binary was built from, which the
  archive carries under `<arch>/licenses/<engine>/`, into
  `engines/licenses/<engine>/`. They are removed when the engine is
  uninstalled or rebuilt from source. An archive without them for that
  engine, or whose `source.json` names no https source, is not installed
  from, and the engine builds from source: the GPL, MIT and BSD terms the
  engines are under require their notices, and for the GPL engines a way to
  the source, to go with every copy of the binary. Maia's archive carries
  lc0 alone: once it is in place the board downloads the nets from where
  their authors publish them, the same download the Repair button runs, so
  no net is conveyed by the project. A failed download fails the install and
  leaves lc0 for Repair to finish, without falling back to an hour-long build.
  An archive that lacks a file an engine declares beside its binary (Arasan's
  `*.nnue` network, Rodent IV's `personalities` and `books`) is not installed
  from either; the installer used to log the gap and install the binary,
  which for Arasan failed at the first search with "failed to open network
  file".

- **Each engine card names its license**: the Engines tab shows the license
  every catalog engine is under (`GPL-3.0`, `MIT`, `BSD-3-Clause`,
  `AGPL-3.0`), and an engine installed from a release archive also links to
  the published source of that build. `GET /api/engines/all` carries both as
  `license_id` and `source_url`; an engine built on the board has an empty
  `source_url` and no link, and an operator-added custom engine has neither.

- **Stoppable, resumable engine installs**: A source build can run for an hour,
  and until now the only way out was to let it finish or reboot the board, which
  threw the work away. An install can now be stopped and picked up later.
  - Stop from the Settings page, or from the options menu the board's progress
    screen opens with TICK. The build stops at the next command boundary; its
    process group is terminated so no compiler is left running.
  - BACK on the board's progress screen leaves the install running rather than
    stopping it, so the board can be used for something else while an engine
    builds. A status-bar indicator shows the build is still going, and the
    engine's own screen offers the way back to it.
  - Stopping keeps the build tree, so resuming continues from the objects already
    compiled instead of starting the build over. A resume point records the git
    ref that was building, and the tree is only reused when the ref still
    matches, so resuming cannot silently produce a binary from a different
    version.
  - Several engines can be paused at once, and starting a different engine's
    install no longer deletes them: each resume point is a marker file inside its
    own engine's build directory rather than a single global slot. An install
    interrupted by a restart or crash is recorded the same way at startup.
  - Starting an install retires that engine's own resume point, since an engine
    that is building is not paused. A card otherwise showed "Stopped at N%" and a
    dead Resume button beside the live progress bar for the whole rebuild, and a
    fresh (non-resume) install left behind a record of a tree it had re-cloned at
    a different ref. Every other engine's paused state is untouched.
  - Discard removes a paused install's tree and resume point to free the space.
    It is destructive and cannot be undone, so it asks for confirmation on both
    the web page and the board. The board offers it at the moment an install
    stops, which is when the user knows whether they want the work back, with
    "keep" as the focused option.
  - Install, stop, resume and discard now do the same thing from either surface,
    because there is only one of each. Engine installs run in the web process
    alone -- it already owned the persisted install state, the resume points, and
    the catalog, repair and custom-engine flows -- and the board asks it to act
    over the sockets that already connect the two, then renders the shared state.
    Previously each process installed on its own manager, so a build stopped on
    the board left a tree the web could neither resume nor reclaim, and both could
    start an install at the same time. The board's own install path is gone rather
    than bridged.
  - New endpoints `POST /api/engines/{stop,resume,discard}`; resume and discard
    name their engine in the body and require authentication, as does stop. Each
    is a single function shared by the HTTP route and the board's request, so the
    rules they enforce are not implemented twice.
  - Engine management on the board requires the web service to be running. It
    says so plainly when it is not, rather than appearing to work.

- **Reckless engine**: Added the Reckless UCI engine (Rust, embedded NNUE,
  AGPL-3.0) to the installable engine catalog. It is the project's first Rust
  engine; because Debian's apt Rust (1.63) is too old for its edition-2024
  sources, both the on-device and CI builds bootstrap a pinned rustup toolchain
  and build `no-syzygy` (no clang dependency). Prebuilt binaries are produced for
  arm64 and armhf.

- **Good Display 2.9\" replacement panels**: Settings → Display tuning
  can select GDEW029I6FD, GDEY029T94, GDEY029Z95, GDEY029T71H, GDEY029F51H,
  or GDEY029F52. Automatic still probes the Centaur V1/V2 controllers and does
  not try these, because each glass has its own controller and voltages.
  The chess screen stays 128×296 and is scaled onto the 168×384 panels.
  GDEW029I6FD is a 4-gray flexible panel. When it is selected, shades that
  other panels dither are drawn as white, light gray, dark gray, and black.
  A change to a gray level loads the GxEPD2_4G 4-gray waveform (about 3
  seconds). The clock and other black-and-white changes use that panel's
  fast partial (about 0.3 seconds); unchanged gray pixels are left undriven,
  which is the experimental mixed update from GxEPD2_4G. A Partial refresh
  only switch for this panel skips that 4-gray waveform. Every update,
  including a piece move, uses the fast partial, and shades are dithered
  until the switch is turned off. Every other panel
  stays black and white with the existing dither. GDEY029T94 uses the SSD1680 fast OTP refresh
  (full activation 0xD7, partial 0xFC). GDEY029T71H is an SSD1685 168×384
  black/white panel with partial refresh. GDEY029F51H (JD79667, ~25 s) and
  GDEY029F52 (JD79661, ~11 s fast) are four-color and refresh the whole
  frame; red highlights use the red ink when three-color mode is on, and
  yellow ink is not used. Each four-color frame after the first re-sends the
  panel's register block before the image, as GxEPD2 does after every
  refresh, and powers the panel on only when idle sleep has powered it off.
  GDEY029Z95 is an SSD1680 black/white/red panel:
  a full refresh (~16 s, activation 0xF7) updates red ink, and the 1.5 s
  partial (activation 0x1C) updates black and white only. On GDEW029I6FD a
  full refresh always uses the 4-gray waveform, so a black-and-white change
  never erases the shades, and the fast partial is used only when no gray
  pixel differs from the frame actually on the glass. With Partial refresh
  only, clearing the screen drives every pixel to white. The GDEY029T94 and
  GDEY029Z95 recipes are offered, accepted, and loaded only while that panel
  is selected; Automatic on a V1 board never lists them, although they share
  the SSD1680 waveform family. GDEY029Z95 also offers the Centaur SSD1680
  waveforms, which drive that glass with three-color mode on (the
  Waveshare GDEM029T94 table gives the steadiest clock there); its own
  vendor recipe stays the default. A panel with no waveform choice rejects a
  waveform change. The boot path and a live change pick the waveform by the
  same rule, so a waveform chosen on GDEY029T94 survives a reboot and
  GDEW029I6FD keeps its own recipe live as well as at boot. Choosing a panel
  re-inits it immediately, after any refresh in progress finishes. If the
  chosen panel does not answer, the working driver stays in use; when it
  does, the System card reports the panel's name, its controller chip, and
  its native size. The display status records the panel beside the chip, so
  a replacement panel's boot does not change which Centaur controller
  Automatic probes first. The Settings diagnostics line for a replacement
  panel names that panel once. Returning to Automatic probes both Centaur
  controllers, as at boot.

- **Three-color (red/white/black) e-paper mode**: Opt-in `[display] three_color`
  switch for tri-color BWR panels, implemented in both the UC8151D (V2) and
  SSD1680 (V1) drivers (tri-color is a property of the panel, not the controller)
  - Fixes the black-into-red bleed by routing the B/W plane to the controller's
    B/W RAM and a parallel red plane to its red RAM (UC8151D `0x10`/`0x13`,
    SSD1680 `0x24`/`0x26`); the mono partial path had written B/W into the red RAM
  - Hybrid refresh: fast black/white updates during normal play; the slow full
    tri-color refresh (~12–15 s) only when red appears, changes, or clears
  - Highlights the checked king and checker, a threatened queen and its attacker,
    the game result line, and losing-side evaluation-graph bars in red
  - Live toggle in the Display tuning settings card and a red web-mirror preview
    (no reboot required)

- **Engine Registry**: Centralized management of UCI chess engine instances
  - Prevents duplicate engine processes
  - Automatic lifecycle management
  - Shared engine access across features

- **Engine Install Queue**: Background installation system for chess engines
  - Queue multiple engines for installation
  - Progress tracking with UI feedback
  - Cancel/clear queue operations
  - Install history

- **Update Checker**: Pull-based update system
  - Checks GitHub releases for new versions
  - Supports stable and nightly channels
  - Download and install from the device

- **Maia Engine Support**: Human-like neural network chess engine
  - Specialized ARM build script with memory management
  - Downloads all 9 ELO-rated weight files (1100-1900)
  - Single-threaded compilation for Raspberry Pi

- **Modern CI/CD**: GitHub Actions workflows
  - Automated testing on Python 3.9, 3.11, 3.13
  - Automated package builds on release tags
  - Nightly builds from main branch
  - Automatic release creation

- **Version Management**
  - VERSION file created during package build
  - `scripts/bump-version.sh` for semantic versioning
  - Proper version comparison for updates

- **Device clock control**: The board keeps no time of its own. It is an
  RTC-less Pi, so at every power-on its clock restarts from whenever it was last
  written and only the network corrects it -- and a board reached over the USB
  link to a laptop has no time source at all. Nothing showed this, so a board
  minutes or hours out was indistinguishable from a correct one until the wrong
  time surfaced somewhere else. Settings now shows what the board's clock reads,
  how far that is from the browser's, and whether network time is switched on
  and actually reaching a server -- "on" and "synchronised" are reported apart,
  because a board that cannot reach a time server reports the first without the
  second.
  - Network Time can be turned on or off from the web Settings page and from the
    board's own System menu, from one shared definition, so both surfaces show
    the same control in the same place.
  - With it off, "Set from this browser" writes the browser's current time to the
    board. This is offered only when sync is known to be off: `timedatectl`
    refuses to step a clock it is synchronising, and a state that could not be
    read is not evidence that it is not. Should sync be switched on between the
    reading and the click, the board's refusal is reported as such rather than as
    a generic failure.
  - A time to be written must fall between 2024-01-01 and 2100-01-01. A clock set
    far outside that range invalidates TLS certificates and reorders the game
    log; the bound is enforced by the privileged helper and again before it is
    called.
  - Both operations are root-only. They run through a single pinned helper
    granted passwordless sudo, which accepts two verbs and validates the argument
    of each, so the grant cannot be used to run anything else. A board installed
    by hand without the grant is told the change did not take, rather than
    failing silently.

- **Your Queen warning can be switched off**: The board warns the player on move
  that their own queen is attacked -- YOUR QUEEN on the display, an LED flash from
  the attacker to the queen, the queen and its attackers in red on a three-colour
  screen, and a banner on the web board. That is help some players do not want,
  and there was no way to decline it. Settings -> Game -> In-Game Alerts now
  carries a "Your Queen Warning" checkbox, on by default, on both the web page and
  the board's own Game menu.
  - Turning it off silences all four surfaces at once. Each of them used to
    re-derive the rule from the position itself, so a partial change would have
    left the LEDs flashing at a red queen with nothing on screen saying why. The
    rule now lives in one pure module (`state/alerts.py`) that every surface
    resolves through, with the preference as an argument.
  - Check has deliberately no such setting. An unanswered check makes every other
    move illegal, so hiding it would let the player build a position the board
    cannot accept, which is a different thing from withholding advice.
  - The change applies to a game in progress, from either surface, without a
    restart: a warning already on screen comes down at the next display refresh.

- **The ? hint lists the next-best moves with their evaluations**: the hint
  showed one move, the engine's best, with no way to see what else was
  playable -- the multi-move hint the original Centaur gives. Settings -> Game
  -> Hint now carries "Hint moves", 1 to 10 and 10 by default, on the web page
  and the board's own Game menu.
  - The best move still appears at once on the alert strip and LEDs, from the
    background analysis. Pressing ? also starts one MultiPV search on the
    analysis engine for that many moves, at full strength and for 2 seconds.
  - When it lands, the moves replace the board diagram as a list, three to a
    page: a header such as "Hint 1-3 of 10", then each move's rank, the move,
    and its evaluation from the side to move (+0.31, M3, -M2). The list is in
    the engine's order; the move already lit stays selected wherever it ranks,
    so the LEDs do not change under the player, and if the search does not
    rank it at all it stays first with no evaluation.
  - DOWN and UP move the selection, shown inverted as in the move list, turn
    the page after the third move, and wrap at both ends; the strip ("2/10")
    and the LEDs follow the selected move. Without a multi-move hint on screen,
    UP and DOWN step the move list as before.
  - With a coach set up, the list's footer reads "TICK: Coach's tip", and TICK
    shows "Coaching..." at once, then the coach's remark on the selected move;
    DOWN or UP returns to the list. A remark that arrives after another move
    was selected is dropped. A waiting engine still takes TICK first.
  - The list and tip leave with the hint: on ? again, and on any move,
    including one that gives check. A hint during move review covers the
    review comment, which returns when the hint goes. A position with fewer
    legal moves offers fewer, and a search that fails, or lands after the hint
    was dismissed or replaced, leaves the hint as it is.
  - 1 shows the best move alone, runs no extra search, and shows the coach's
    remark on its own as before. A stored value outside 1 to 10 is held to that
    range. A Hand+Brain player's hint stays a single move, as before.

- **Move times in exported games**: An exported game carried the moves and
  nothing about the time they took, so a game reviewed later gave no sign of
  where the player burned their clock. Each move now carries the time it took,
  timed games also carry the mover's remaining time, and the game carries a
  standard time-control tag. The 1994 PGN standard has no per-move timing; the
  Proposed Supplement adds it by embedding commands in ordinary comments, which
  is what every other producer of move times emits, so the file stays readable
  by anything that reads PGN.
  - Times are reported to a tenth of a second. They are measured to the
    millisecond, and rounding to whole seconds discarded up to half a second
    from every move -- an error that accumulates the moment anything sums the
    moves, and one that collapsed a 4.4 second reply and a 4.6 second one onto
    figures with nothing to tell them apart. Remaining time stays at whole
    seconds, because the clock holds no finer reading to report.
  - Timing is taken from a monotonic timer at the instant a move is confirmed,
    not from the database row's timestamp and not from the wall clock. The row is
    written by a background worker an unbounded time later, so differencing those
    would charge the player for the queue; and the board's wall clock is stepped
    by network time shortly after boot, by an amount that lands squarely in the
    range of a real think time, so a wall-clock difference would report the
    correction as deliberation.
  - A takeback drops the retracted move's time and re-anchors, so a player who
    thinks for a minute, takes the move back and replays instantly is not charged
    the whole minute against the replayed move.
  - An engine's or remote opponent's move is timed from the previous move to
    the moment the game plays it, which is when it is indicated. The time the
    player then spends making it on the physical board counts toward the
    player's own next move, since the player is occupied for that span, so
    consecutive times still sum to the length of the game, and an engine move's
    time agrees with its clock, which stops at the same instant.
  - An untimed game gets elapsed times only. Its clock reads zero for both sides,
    so reporting remaining time there would export a casual game as though both
    players had flagged on every move.
  - A time-odds control has no representation in the standard tag, which is read
    as applying to both players. The standard tag is written as "unknown" and the
    two sides are reported separately, so nothing false is claimed and nothing is
    lost. Writing the odds into the standard tag would either be rejected by a
    conforming parser or understate one side's budget.

- **Lichess is one play path**: Human vs Lichess now starts the same way as
  Human vs Engine (PLAY, or Lichess Lobby → Seek New Game). A new seek asks for
  the side the Players color control did not give the human -- White stays on
  player 1's physical side, Black on player 2, and the e-paper rotates rather
  than the pieces when the match assigns a color other than the one chosen.
  The seek offers the Game time control (whole minutes plus
  Fischer increment), rated from the Rated toggle, and the rating range from the
  bound account on the active host. Once the Board API stream starts, the
  e-paper clock follows Lichess remaining time and increment (untimed for
  unlimited correspondence). A second launcher had forced Human White and
  minutes+0, skipped PLAY's game widgets, and froze the board when its imports
  were stale. That launcher is gone. Ongoing and Challenges still join by id, then
  sit in the same game. A Lichess player chooses a credential listed as
  server:user (`lichess.org:Alice`, `lichess.dev:Bob`). Org and .dev are hosts
  on the Lichess plugin, not a second account type and not a Game toggle;
  the bound credential's host is the server the token is sent to. Credentials
  are managed under Players → Lichess Settings. The
  waiting splash
  lists the seek (clock, rated, color, host:user, rating range); when the stream accepts, the board remaps the human to
  the stream's color (White remains player 1, Black player 2), rotates the
  e-paper if they play Black, and shows "Game started / You play
  White" (or Black) until the first move or five seconds. BACK during seek cancels;
  Abort is on the in-game BACK menu while abort is still legal; Resign still ends
  on the game-over screen. Credentials are managed under Players → Lichess
  Settings → Accounts, not a Token row on Play. A leftover `[lichess]` token is
  promoted to a host:user credential on boot when the username is already
  cached (no network). `game.lichess_use_dev` selects `dev:` for that one
  copy, matching how player bindings already migrate. A token with no cached
  username stays in `[lichess]` until Lichess Settings can resolve it.

- **Ready-to-install update copy names the version**: A staged update used to
  say only "Update Ready to Install!" (and "Ready!" on the board), so which
  build would be applied was not visible. The Settings card, the top-of-page
  banner, the navbar indicator, and the board's Updates / Install Pending rows
  now include the pending version, matching the "Update Available: v…" line
  that already named it before the download.

- **An engine profile is named after what it sets**: a profile is a section in
  the engine's `.uci` file, and its name used to be four things at once -- the
  profile's identity, the value the player-strength and Original Centaur settings
  store to point at it, the address the editor saves and deletes through, and the
  text shown in every picker. Every awkward rule in this area was the price of
  that: `Default` could not be edited because the seed owns the name, saving asked
  whether to rename a rung whose Elo had moved, a profile whose name differed only
  in capitalisation from another silently overwrote it, and a rename left the
  settings that referenced it naming nothing. A profile now has a generated
  identity of its own, and its label is composed from its own option values -- so
  `1600 ELO` is read back from the `UCI_Elo` the profile sets, and a Maia rung
  from the net it selects, with the Elo stored once and nothing to drift out of
  step with it. Naming a profile is optional and is an ordinary edit like any
  other value: a name is shown in place of the composed label, clearing it returns
  the profile to that label, and neither can strand a setting, because no setting
  refers to a profile by name. Which values compose the label is declared per
  engine and can be narrowed per install (the `ProfileLabel` key in the `.uci`
  file's `[DEFAULT]`), with unknown keys ignored and a guard that falls back to
  the declaration rather than labelling a profile with, say, its hash size.
  Existing configuration keeps working untouched: a strength stored under an old
  name still resolves, and "Reset profiles" moves an engine to the new layout.
  Editing `Default` now creates a new profile rather than refusing, since the
  identity it needs is minted rather than typed.

- **Engine profile settings save as they are changed**: the profile editor was
  the last page holding edits behind a button, so a strength changed and left
  unsaved played the old value with nothing on screen saying so, while every
  value on the Settings page and every board menu already persisted as it was
  set. An edit to an existing profile is now written shortly after it stops
  changing, which makes dragging a slider one write rather than one per step. A
  cleared number is left unwritten until it has been retyped, because an empty
  field means "use the engine's own value" and saving it mid-retype would drop
  the setting the profile exists to make. Creating a profile -- including editing
  `Default`, which forks one -- keeps its button, since each press mints an
  identity and so is the one save that cannot be repeated harmlessly.

- **Engine list groups and orders itself by rating**: The Settings engine list
  puts each engine in a strength group and, within it, lists the strongest
  first. Both now follow the engine's published rating, recorded once in the
  engine catalog and sent to the page with the rest of its details.
  - Reckless, the strongest engine in the catalog, was listed under Specialty
    alongside the deliberately weak engines, because the page decided the groups
    from lists of engine names written into the page itself and anything absent
    from them fell through to Specialty. It now leads the Top Tier group.
  - Group membership is a rating band (3300+ for Top Tier, 2900+ for Strong),
    so adding an engine to the catalog files it correctly without touching the
    page, and the two can no longer disagree about where an engine belongs.
  - The page also stopped recognising the engine that ships with the system by
    name, and asks whether it is a system package instead, which is what the
    "System" badge and the absent Uninstall button actually depend on.

- **One Settings order for the board and the web**: The web's Settings tabs were
  ordered by a list written into the page, while the board's Settings menu was
  ordered by the shared menu catalog. Two lists for one decision, and they had
  drifted: Agents appeared third on the board and seventh on the web. The web now
  takes its tab sequence from the catalog it already fetches, so the order exists
  in one place and a change moves both surfaces together.
  - Agents moves on the board to sit after Engines, matching where the web had
    it, since the web's order was the one being kept.

- **About opens the board's System screen, as it opens the web's System tab**:
  The web's System tab leads with the device's version, hardware and memory; the
  board listed the same information fourth, between Reset Settings and Power.
  Sharing the catalog fixed the order of the Settings sections but not the order
  inside them, and System was where the two had drifted. About is now the first
  System row on the board, and the rows the two surfaces share appear in the same
  sequence on both.
  - The web's Connectivity cards now come from the same catalog container the
    board's Connectivity menu is built from. The order they were written in
    happened to match, but nothing held them together, which is how System
    drifted. WiFi, Bluetooth, Chromecast and Accounts are unchanged.

- **The whole frontend lint is a gate**: `npm run lint` reported 44 errors and
  was allowed to, because only a security-rule subset of it blocked a commit or
  a build. The subset was drawn when the rest had a backlog; that reasoning made
  the backlog permanent, and a green commit said nothing about the rules that
  were finding real defects. The backlog is cleared, the subset config is gone,
  and the pre-commit hook and CI both run the one full ruleset, failing on
  warnings so a suppression cannot outlive the finding it was written for. Three
  suppressions remain, each on a load-once-on-mount effect, where the rule
  reports a call it cannot follow past its first await.
  - Nine callbacks that retry after a login referred to themselves through the
    `const` they were being assigned to, a read inside the callback's own
    initializer that would have thrown had it ever run during the assignment.
    They also cost the compiler its analysis of the surrounding component, which
    is what produced most of the rest of the report.
  - The move list in Analysis, the optimistic piece in the live board and the
    chosen month in Games were each corrected by an effect after the render that
    got them wrong, so an arriving move was painted once against the previous
    list, and a piece stood on its optimistic square for a frame after the board
    had said otherwise. All three are settled during the render that first sees
    the new data.
  - The coach panel keeps its remarks in state rather than a ref and works out
    what to show from the move being viewed, so a coached move appears without a
    loading line and a failure is no longer shown against the next move while it
    loads. Its behaviour had no test; it has seven now.
  - The API and login dialogs stayed mounted while closed and cleared themselves
    from an effect on reopening. They exist only while open, so each opening
    starts fresh.
  - The account-slot rules and the catalog row renderer moved out of the pages
    that also export components, which restores Fast Refresh for those files,
    and the duplicate account record type in Connectivity now comes from the one
    definition.

- **Positions is a main-menu entry on the board**: Choosing a position starts a
  game from it, but the board listed it among the device settings while the web
  has always given it a page of its own, reached from the main navigation. The
  board now lists Positions in its main menu, between PLAY and Original Centaur,
  and Settings no longer offers it. Every Settings entry that remains backs a web
  tab.
  - Positions, Original Centaur and Settings are now the same height below PLAY,
    which stays the largest row on the screen. The main menu allocates height by
    weight, so Settings gave up its extra height to pay for the new row and all
    four still fit without scrolling.
  - Leaving a position game reopens the Positions list as before; backing out of
    that list now returns to the main menu rather than into Settings.

- **Board and web show the same engine list**: Each surface used to build its own
  list from the shared catalog, so every rule about how the list is presented was
  written twice and only some rules got written twice. They now render one
  view-model, the way both already render one menu catalog.
  - The board groups engines by strength and lists the strongest first, instead
    of sorting installed-first and then alphabetically. The order no longer
    depends on what happens to be installed, so two boards show the same catalog
    the same way.
  - An engine this device cannot build is greyed out on the board with the reason,
    rather than offering an Install that is refused the moment it is pressed.
  - Engines added by the operator now appear on the board, under their own
    heading. Previously an engine uploaded from a phone was invisible on the
    device it was uploaded for.
  - An installed engine missing its companion weights says "Needs repair" in the
    list, and a stopped install shows how far it got, so neither has to be
    discovered by opening the engine.

- **Project Structure**: Complete reorganization
  - Source code moved to `src/universalchess/`
  - Build scripts moved to `scripts/`
  - Packaging files in `packaging/`
  - Development tools in `tools/`

- **Package Architecture**: Changed to `all` (architecture-independent)
  - Python code works on both armhf and arm64
  - Engine binaries handled separately

- **Entry Point**: Renamed from `universal.py` to `main.py`

- **Board Controller**: Explicit initialization instead of import-time
  - Better test isolation
  - Cleaner startup sequence

- **Starting the board is a function, not a side effect of importing it**:
  `main.py` began the product while it was still being imported -- the previous
  shutdown audit, resource loading, the e-paper controller probe and the board
  handshake were all top-level statements. Importing the entry point therefore
  booted the board, so no test could import it: the file held the main loop, the
  menu dispatch and the board-command routing, and every test that needed one of
  them either duplicated the logic or asserted against the source text. Those
  steps now live in `app/bootstrap.py:boot()`, and `main.py` is a dozen lines
  that call it and then run the application (`app/board_app.py`). The order
  boot() runs them in is the order the hardware requires, and a test now holds
  that order, which nothing checked while it was a run of statements.
  - The panel bring-up (controller probe, waveform profile, `[display]`
    settings) moved to `app/display_boot.py`, and the previous-shutdown audit to
    `board/boot_report.py`. The About screen read that verdict by importing the
    entry point mid-render, which was the one runtime import of `main` in the
    tree -- and would have booted the board from inside a widget had the module
    not already been loaded.
  - The startup splash is now shared through `app/startup_splash.py`, so the
    slow imports still name what they are waiting on while the panel is up.
  - The Bluetooth stack (`bluetooth`, `gi`, `dbus`) is stubbed for tests
    alongside the SPI and GPIO modules it sits beside, since it is the same kind
    of dependency: a host facility that is absent off a Pi and mocked by every
    test that reaches it. With that, the application module imports in a test in
    a fifth of a second.
  - Live display tuning now reads the Manager from the board module rather than
    from a variable captured at startup, so a panel that only came up on the
    late-initialization path is tuned as well.

- **The labels and readings the two apps share are computed in one place**: the
  board and the web each had their own copy of the `[display]` settings reader
  and of the coach's language reader, byte for byte, so a change to one was a
  silent divergence between the screen and the browser. Both now call one
  function -- `board/display_settings.py` and
  `language_service.current_coach_language_name()`. The labels the board draws
  from its own settings (the two Time Control rows, the engine picker row, the
  player summaries, a player's default name and the strength an engine's stored
  section actually plays) moved out of the application module to the modules
  that own the data, taking their settings as arguments instead of reading a
  singleton, and are tested directly for the first time. Telling both players
  that a side resigned is now the player manager's `on_resign`, beside
  `on_takeback`, rather than a closure written out once per resign gesture.

- **The two player slots were named by three separate copies of the same
  string**: `"PlayerOne"` and `"PlayerTwo"` name the sections every board's
  `centaur.ini` stores its players in, and the board, the web app and the Lichess
  account store each spelled them out for themselves. A rename would have reached
  some readers and not others, which reads on the board as players that revert to
  defaults. They now live beside the dataclass that reads them, with a test
  asserting the literals rather than only the symbols, because the text is the
  contract with configs already on disk.

- **A board key that was handled could still count towards recovery**: five
  consecutive presses that reach nothing mean the board has stopped routing keys,
  so it tears down the game and returns to the main menu on its own. The counter
  was cleared in nineteen separate branches of the key router, and a branch that
  handled a key without clearing it let the count climb through presses that were
  working -- so the fifth one abandoned a game that was playing perfectly. Handling
  a key and recording it are now one step, and the priority order the router
  follows (shutdown, held OK, overlays, then the screen) is stated once instead of
  being the order of nineteen blocks.

- **A subsystem that refused to stop could cost the battery**: shutdown released
  eleven subsystems, each with its own copy of "call the teardown, log whatever it
  raised". The steps after a failure include putting the controller to sleep, and a
  controller left awake keeps drawing from the battery for as long as the board is
  off -- a board that will not start days later, with nothing on screen to say why.
  Every step now runs regardless of the ones before it, the sleep command is
  reached even when the power-off beep or the LED cascade fails, and every failure
  is reported rather than only the first.

- **A game's handles are discarded together or not at all**: the protocol,
  display, controller, coach and Lichess session that exist only while a game is
  being played were five module-level names, released by a teardown that cleared
  each one separately. Nothing checked that it reached all of them, and a handle
  it missed survived into the next game -- drawing on a display that game does not
  own, or routing board events into a game that has already ended. The order also
  mattered and was recorded nowhere: the Lichess session holds the started-splash
  timer, so a game that ended within five seconds of starting could paint game
  widgets over the menu that replaced it. Both are now stated once, and the
  handles return to their defaults even when a component's own cleanup raises,
  which previously abandoned everything after it.

- **The application's own state has owners, and each one is tested**: the board
  held its state as seventy module-level names, so behaviour that existed only as
  a rule about them -- which overlay gets a key first, that a stop must set two
  flags, that five unanswered presses mean the board is stuck -- could only be
  read by reading the 8,000-line application and could not be tested at all. The
  overlays that consume keys (help tip, error splash, keyboard, pairing prompt)
  are now `app/modals.py`, with their priority order stated once instead of being
  the order of four `if` blocks. `running` and `kill` become
  `app/lifecycle.py`, one flag with a reason, which also carries whether the stop
  was a power-off and guards teardown against running twice; one caller used to
  set only `kill`. The unanswered-key counter that recovers a wedged board is
  `app/key_recovery.py`. Which engines can be played and how strong each can be
  set moved to the engine modules that own them, cache included, so the web can
  ask the same questions. Turning a player slot's settings into a player is
  another: it was a closure inside the 750-line game builder, so nothing checked
  that an unnamed engine carries its strength label into the PGN, that a novelty
  engine such as Worstfish runs its policy over the shared Stockfish instead of
  starting a second one, or that a player type left behind by a downgrade still
  yields a player rather than a side that can never move. It is `players/factory.py`
  with eighteen tests. Which screen is showing is one more: "a menu is on
  screen" was written eight times as `state == MENU or state == SETTINGS`, so a
  screen added without being added there reads as "in game" and sends board keys
  and piece lifts to a game that is not showing. Named once in `app/session.py`,
  with a test that fails if a screen is left unclassified.

- **The main loop decides what to do next, and the decision is tested**: twelve
  conditions are consulted on every pass -- five kinds of deferred repair while a
  game runs, seven things to settle before the menu is drawn -- and they were two
  `if`/`continue` ladders inside the loop. Their priority was whatever order the
  branches happened to be in, and nothing established that a condition losing a
  pass was still waiting on the next one, which is the half that fails quietly: a
  claim that discards what it did not act on loses a web settings change made in
  the same moment as a game rebuild, and draining the queued piece events without
  entering the game throws away the lift half of the user's first move. Both
  choices are now functions of the pending state (`app/game_step.py`,
  `app/menu_step.py`) that claim exactly one condition, with every pairing of the
  twelve asserted in both directions. Turning the path saved at shutdown into the
  screen to reopen had drifted into two copies of the same classification, one of
  which handled an empty saved path and one of which would have raised on it
  during startup, before the display exists to report it; they are now one.

- **`UC_DATABASE_URI` selects the database ahead of the settings file**: the
  database came only from `[DATABASE] database_uri` or the default under
  `/opt/universalchess/db`, so the test run chose its in-memory database by
  having sixty test modules each replace the URI function as they were
  imported. Whichever pytest imported first decided, and a test file run on its
  own opened the board's database file and failed with "unable to open database
  file". The variable, when set and not empty, is used as the SQLAlchemy URI
  before the settings file is read. The test configuration sets it before any
  application import, and a test that replaces the URI function fails the
  module-isolation check.

### Changed

- **The certificate install page has one address**: the page answered at
  `http://<hostname>.local/`, the address the board's Wi-Fi screen shows, and
  also at `/ca-install` on both ports, which the app's links used, including
  over HTTPS, where a browser already has the certificate or has clicked past
  the warning and the page has nothing to install. The app now serves the
  page at its root when nginx forwards plain HTTP, and the app itself over
  HTTPS; `/ca-install` is gone, and every link in the app and on the removal
  page points at the root. The System tab's HTTPS Certificate card, which is
  only read over HTTPS, no longer offers "Install it on this device"; it
  names the plain-HTTP address to open on another phone or computer instead,
  in all nine languages.

- **The certificate install page shows the app's knight logo**: the header
  of the install page showed the Unicode knight character, which looked nothing
  like the app. It now shows the navbar's knight image. The page is served
  over plain HTTP for devices that do not yet trust the board, so nginx's
  port-80 listener now serves `/icons/logo-full.png` as well, instead of
  redirecting it to HTTPS, where the image would fail to load on exactly
  those devices.

- **The certificate install page's button says whether the certificate is
  installed**: the green "I've installed it — go to Universal Chess" button
  made the claim without checking it. The page already fetches an empty
  response served with the board's certificate on port 8444; the button now
  reads "Installed — go to Universal Chess" (green) when that fetch completes,
  "Not installed — go to Universal Chess anyway" (outlined amber) when the
  browser refuses it, and "Go to Universal Chess" (neutral) while checking or
  when no answer is possible. The check runs again whenever the page regains
  focus or becomes visible, so returning from installing the certificate
  updates the button and the banner without a reload; a return during a check
  queues one more, since the running handshake may predate the install. The
  card now says what the certificate is valid for, listing every name it
  covers (`<hostname>.local`, `<hostname>`) in place
  of "It cannot be used to create certificates for other sites", and what is
  lost without it: the browser's insecure-connection warning, no service
  worker, and no app (PWA) install offer in Chrome and Edge. All nine
  languages are updated.

- **Three-color mode is offered only for glass with red ink**: The
  Three-color (red) switch was shown for Automatic and GDEY029T94, whose
  glass is black and white, and appeared on every panel for the moment
  before Display tuning loaded. It is now shown only for GDEY029Z95,
  GDEY029F51H and GDEY029F52. On any other panel a switch left on from one
  of those is not applied at boot or live, the card reports it off, and a
  request to turn it on is rejected. Choosing another panel no longer
  carries the previous panel's red setting in the same request.

- **Per-engine Hash / Threads stay hidden while Use shared defaults is
  on, and share the device slider caps**: the overlay used Stockfish's
  advertised range (Hash 2048, Threads 1024) next to Shared engine
  defaults on a 16 MB / 8-thread track, and showed those controls
  disabled when the engine was inheriting the shared set. The overlay
  sliders now use the same Hash / Threads / Move Overhead ceilings as
  the shared card, and they are shown only after Use shared defaults is
  turned off.

- **The number box beside each Settings slider is sized to its text**:
  the box next to the engine, shared-default and tablebase sliders was a
  fixed 72 px wide with the browser's up/down arrows inside it. It is now
  4.5 em wide with no arrows, and its digits are equal width, so the
  value keeps its position as the slider moves. A value is still typed
  into the box or set with the slider.

- **Player engine choice is Profile, not ELO / Style**: The Players
  picker (and Original Centaur's matching control) listed engine
  profiles as "ELO / Style" or "Strength", so a Rodent personality and
  a Stockfish Elo rung looked like two different settings, and the word
  profile was spent on the Display waveform instead. Both pickers are
  now Profile, whose shown name is the Elo, style, or both that the
  profile sets. Display tuning calls the recipe Waveform.

- **Koivisto's ARM rewrite is one script, and says which files it changed**:
  the rewrite of Koivisto's AArch64-only NEON code was two copies of the same
  `sed` commands, one in the board's build and one in the CI engine build,
  kept alike by hand. Both now run `scripts/patch-koivisto-neon.sh`, which
  opens each file it changes with a dated line saying it was modified, as
  GPLv3 section 5(a) asks of a modified Koivisto that is passed on. When
  upstream reshapes a line the rewrite matches, the install stops before
  compiling with a message naming the file, where it used to fail later with
  an ARMv7 compile error.

- **The web app is built and tested on Node 26**: the four workflows that
  build the web app move from Node 22 to 26, `package.json` declares Node
  26 as the floor so an older Node fails at install rather than partway
  through a build, and `@types/node` follows to 26. Node 25 and later define
  a global `localStorage` that is undefined unless `--localstorage-file` is
  given, and it shadowed jsdom's, so every test of a component that reads
  `localStorage` failed with "Cannot read properties of undefined". The
  test workers now start with `--no-experimental-webstorage`, which leaves
  jsdom's storage in place.

- **The web app's libraries move to their newest compatible releases**: the
  lockfile takes every update its version ranges allow. The bundle the board
  serves moves React and React DOM from 19.2.7 to 19.3.1, TanStack Query to
  5.108.7, `react-chessboard` to 5.12.4, Chart.js to 4.6.3, `i18next` to
  26.7.2, `react-i18next` to 17.1.13, Zustand to 5.1.0, and the Inter and
  JetBrains Mono fonts to 5.3.1. The build and test tools take patch and
  minor releases, including Vite 7.3.8, ESLint 9.39.5 and `typescript-eslint`
  8.75.0. `package.json` is unchanged, since every release is inside its
  ranges.

- **The web app is bundled by Vite 8**: the bundle the board serves is now
  built by Rolldown and minified by Oxc and Lightning CSS, in place of Rollup
  and esbuild, with `@vitejs/plugin-react` 6. The build still targets the
  browsers Vite 7 did (Chrome and Edge 107, Firefox 104, Safari 16), now
  stated in `vite.config.ts`: Vite 8's own default starts at Safari 16.4, and
  for that target Lightning CSS writes width media queries in range syntax,
  `(width>=1024px)`, which Safari before 16.4 treats as never matching, so
  phones on iOS 16.0 to 16.3 would have lost the narrow-screen layout. The
  shipped files, the service worker's precache list and the manifest are
  otherwise the same, and the CSS keeps every rule.

- **The web app translates through i18next 27 and react-i18next 18**:
  i18next 27 renders an empty translation as the fallback language's, where 26
  rendered nothing. Two confirmation dialogs -- powering the board off from
  Board Control, and setting up a position during a game -- built their
  sentence from a fragment before the bold name and one after it, and Turkish
  names the button first, so its leading fragment was empty and the power-off
  confirmation would have read "Holding Play düğmesini ...". Each sentence is
  now a single translation with the name marked inside it, so every language
  places the name itself, and a test fails on any empty translation. A custom
  position's name stays text inside the sentence even when it contains markup.
  Every language renders as before.

- **An engine's, a Lichess opponent's or a connected app's move is in the game
  the moment it is indicated**: an indicated move waited as a pending move,
  its from/to lit, until the pieces had been moved to show it, so the
  e-paper, the web board, the game record and the clock all stayed on the
  position before it while the player carried it out; the original board
  plays the move at once. The game now plays an indicated move as soon as the
  engine finishes, the Lichess stream delivers it, or the app lights it, and
  correction mode shows it on the pieces: its from/to is lit as a move, a
  castle's rook and an en-passant capture are guided as further steps, a
  piece moved off the move gets the fast error lights with one wrong-move
  tone, and once the pieces match a confirmation tone sounds, the landing
  square flashes and the side to move is asked. Every source of moves takes
  this one path.
  - A move made with the player's own pieces before the indicated move is
    made is refused. Putting the player's own last move back before making
    the indicated reply takes back both moves, since the pieces never showed
    the reply; this also reopens a game the reply ended by checkmate.
  - In a timed game against a local engine the engine's clock stops when its
    move is played, neither side counts for the engine-move clock delay
    (default 1 second), and then the player's clock starts, or at once if
    the ply count changes first. A Lichess opponent's or an app's move gets
    no delay.
  - An app's lit promotion asks for the piece on the e-paper as soon as the
    lights arrive, then plays it; an answer given after the session ended or
    the position changed plays nothing. The Millennium, Pegasus and Chessnut
    emulators no longer paint the lights of a move the game played. The app
    is told of the move with the lift/place events a board would report, and
    the pieces' own moves are withheld from it until they match the game.
  - A Hand+Brain REVERSE engine's move is played the moment it is found; the
    piece type can be chosen again only while the engine is still searching.

- **Long remaining times drop seconds, then switch to days**: Ten
  hours and up still rendered as ``H:MM:SS``, so a correspondence
  remainder of a day or more read as ``30:00:00`` and the seconds field
  kept ticking. From ten hours the clock now shows ``10 h 50 m`` (a
  colon ``10:00`` would be the same string as ten minutes). A day or
  more is ``1 day 6 h`` / ``2 days 0 h``. Under ten hours the existing
  ``M:SS`` / ``H:MM:SS`` strings are unchanged. The e-paper clock, the
  game-over footer, and the web clock share one formatter.

- **A board game's stored source is the label `local`, not a file path**:
  `Game.source` held the absolute path of the module that subscribed to the
  game manager, read from the caller's stack frame, so every game wrote the
  install path of `controllers/local.py` into the database, and a game
  manager that was never subscribed stored an empty source. The game manager
  now stores `local` from the start. The Games list and the WebDAV PGN names
  (`{id}_local_{event}.pgn`) already reduced the path to `local`, so they
  read the same; games stored earlier keep their path.

- **Each move-time command in an exported game is a comment of its own**:
  The board's python-chess moves from 1.11.2 to 2.0.0, which keeps a move's
  comments as a list instead of one string. An exported move that read
  `{ [%clk 0:03:05] [%emt 0:00:05] }` now reads
  `{ [%clk 0:03:05] } { [%emt 0:00:05] }`, and stored text on the move stays
  in a comment before them instead of sharing one. PGN permits consecutive
  comments, and the values read back unchanged.

### Removed

- **Cancel on the Lichess next-game prompt**: After a board-reset or a
  remote end, the menu listed Lichess Lobby, Seek New Game, and Cancel,
  with Cancel highlighted so a stray TICK could not seek. BACK already
  left without seeking, so the Cancel row duplicated it. The prompt is
  now Lobby and Seek, with Lobby highlighted: TICK opens the lobby, BACK
  returns to the menu.

- **Lichess as a Players Type**: The Type picker listed Lichess next to
  Human, Engine, and Hand+Brain. Saving that type blocked Positions and
  made PLAY post a seek even when the user wanted a local game. The
  option is gone; a leftover slot is stored as Human. Lichess remains
  an account type so tokens can still be added. The factory still
  builds a Lichess player when the lobby substitutes the pairing.

- **High contrast (experimental) in Display tuning**: The switch raised
  the panel drive voltages above the selected waveform's own values: SSD1680
  source and VCOM, IL3820 VCOM (0xA8 to 0x44), and UC8151D VCOM_DC (+0x08).
  The register values were never checked against the panel datasheets, a
  VCOM shift is the usual cause of DC imbalance and permanent burn-in, and
  the setting was saved and re-applied at every boot, so a brief test could
  stay on indefinitely. The switch, its `high_contrast` and
  `high_contrast_supported` fields in `/api/system/display-tuning`, and the
  driver overrides are gone. A `[display] high_contrast` key already in
  `centaur.ini` is ignored, and posting `high_contrast` alone is rejected as a
  body with no known field. A faint image is addressed by choosing another
  waveform.

- **Dead `GET /api/engines`**: superseded by `/api/engines/all`, which the web app
  actually calls, and unused by anything for long enough that it still listed
  every catalog engine while omitting operator-added ones. Its failure path
  returned a hand-written Stockfish entry, reporting an engine as installed
  without having checked -- exactly the fabricated fallback that is worse than an
  error.

- **Deprecated Engines**: Fire, Laser (x86-only, incompatible with ARM)
- **Legacy CI**: the Docker-based cron release system, kept in
  `.github/legacy-ci/` for reference, is deleted. Its `release-dgtcm.sh` read
  `DGTCentaurMods/DEBIAN/versions`, `../build.sh` and `CI/`, none of which
  exist, so it could not run, and its release notes still pointed users at
  the removed card-setup tool. GitHub Actions builds and releases the package.
- **DGTCentaurMods bootstrap installers**: `tools/bootstrap/setup.sh` and
  `setup.ps1` downloaded the DGTCentaurMods 1.x `.deb` from the
  `EdNekebno/DGTCentaurMods` releases with no checksum, so they installed the
  pre-rename project, not Universal Chess.
- **Raspberry Pi OS Bullseye and Python 3.9 on the board**: Debian ended
  Bullseye's long-term security support on 2026-08-31, and the vendored wheel
  lock was already resolved for Bookworm's Python 3.11. Code was still written
  for 3.9, which twice let a change that only runs on 3.10 or later break
  features on 3.9 boards. The package's `python3` dependency now excludes
  Bullseye, so apt refuses to install an update on a Bullseye board instead of
  installing one that fails at runtime. A Bullseye board keeps its installed
  version; reflashing it with Trixie, as the install guide describes, brings it
  back onto updates. The SD-card setup tool, which runs on the user's computer,
  still needs only Python 3.9, the version macOS ships.
- **Raspberry Pi OS Bookworm and Python 3.11 on the board**: no published
  build ever installed on Bookworm. The postinst installs the vendored wheels
  offline, every `berserk` release since 0.12.0 requires `requests>=2.28.2`,
  and Bookworm's `python3-requests` is 2.28.1, so pip found no matching
  `requests` and the postinst stopped. The web app also needed newer
  libraries than Bookworm ships, such as the cryptography that provides
  `CertificateIssuerPrivateKeyTypes` (Bookworm has 38) and SQLAlchemy 2.0
  (Bookworm has 1.4.46). Nothing caught this because every check stood in
  for Debian's packages with the newest PyPI release, and the test board runs
  Trixie. Trixie (Python 3.13) is now the only supported release: the package
  depends on `python3 (>= 3.13)`, and ruff, CI, tox and the wheel-lock
  resolver all target 3.13. Raspberry Pi OS Trixie's 32-bit image runs on
  every Raspberry Pi model, so no Centaur board is left without a supported
  OS; a Bookworm board is reflashed with Trixie.
- **Obsolete Tests**: Removed outdated promotion hardware tests
- **Legacy shutdown-time updater**: `scripts/update.sh` shipped to every board and
  was reachable by nothing: it installed `dgtcentaurmods_armhf.deb`, a package
  this project does not build, from an update-on-shutdown flow that Settings ->
  System replaced. Its last line started the controller sleep hook, so the file
  was also a stray way to power the board off.
- **Legacy card-setup tool**: `tools/card-setup-tool` installed
  `DGTCentaurMods_armhf.deb` on first boot and drew its progress through
  `DGTCentaurMods.display`, names this project no longer builds or ships, so it
  could not set up a card with a current release. Only the retired legacy CI
  packaged it; `tools/sd-card-setup` is the card setup path. Its first-boot
  runner also passed every command through a shell and extracted into a fixed
  `/tmp` directory.
- **The `simple_centaur` dev probe**: it loaded and exercised
  `DGTCentaurMods.board.simple_centaur`, a minimal controller that no longer
  exists under either package name, so it exited at startup.
- **The five standalone Centaur serial probes** (`centaur`, `centaur_min`,
  `centaur_one`, `centaur_notify` and `centaur_notify_events` in
  `tools/dev-tools/probes`): each carried its own copy of the board's address
  discovery and packet framing from the protocol work of late 2025, which
  `universalchess.board.sync_centaur` and `services/centaur_serial` now
  implement and test, and two still named an `async_centaur.py` that no longer
  exists. The `board` probe exercises the board through the package, and
  `tools/dev-tools/proxies/centaur.py` monitors live serial traffic.
- **The VM setup in `scripts/vm-setup`**: it built a Debian Bullseye VM on a
  Mac to run the factory DGT Centaur software, relaying the board's serial port
  to it over TCP and its e-paper display through a proxy. The factory `centaur`
  binary is 32-bit ARM, which an Intel Mac VM cannot run, and the setup script
  never enabled armhf multiarch for an Apple Silicon one; the script also
  stopped at apt asking for `pyserial`, a package Debian does not have, and
  still used `DGTCentaurMods` paths. The e-paper half could not work at all:
  the server imported its display service from `DGTCentaurMods.display`, the
  client registered its driver only in its own process, and the wrapper set
  environment variables nothing reads. The board runs the factory software
  itself (System -> Original Centaur Software), and
  `tools/dev-tools/proxies/centaur.py` monitors its serial traffic there.
- **The `epaper/reset_display.py` script**: it always drove the UC8151D panel,
  whatever glass the board has, through a `sys.path` import of `epaper` as a
  top-level package, and it reported a failed init, or any exception, by
  printing a message and exiting 0. Nothing ran it.
- **`UC_CENTAUR_SERIAL_DEVICE`**: the variable pointed the translate-mode
  serial tap at a node other than `/dev/ttyS0`, but the root helper the tap
  runs through accepts only `/dev/ttyS0`, so with it set every tap step was
  refused and Original Centaur ran without the held-BACK exit. The startup
  heal also used it, and when a parked `.real` was present for that node,
  the refused move raised before the board port was opened. The tap and the heal now
  always use `/dev/ttyS0`. That Centaur opens `/dev/ttyAMA0` on a CM5 or
  Pi 5, the case the variable was for, was never confirmed on a board.

### Fixed

- **Web-app and analyzer advisories cleared**: the development lockfile
  moves ``vite`` to 7.3.7 and ``vitest`` / ``@vitest/mocker`` to 4.1.12,
  and overrides ``zod`` to 4.6.7 so Dependabot's open vite, vitest, and
  zod findings close. ``requirements-dev.txt`` pins ``semgrep`` 1.183.0
  (from 1.166.0), which clears the prior mcp/pyjwt findings pulled into
  CI; remaining mcp/otel CVEs wait on a newer Semgrep release that
  accepts those patches. These packages are build and analyze tools, not
  the bundle the board serves.

- **The `board` dev probe starts again**: it put a `DGTCentaurMods/opt`
  directory on the import path and imported from the pre-rename
  `DGTCentaurMods` package, so it exited at startup. It now imports
  `universalchess` from this checkout's `src/`. Its battery readout called
  `getBatteryLevel`, which the board module no longer has; it now requests the
  battery byte and decodes it with the same function the board's polling
  service uses.

- **The `board` dev probe shows why a board call failed**: every command caught
  any exception and printed only its message, so the traceback was lost, a
  failed one-shot run such as `--leds-off` exited 0, and a `ValueError` raised
  by the board was reported as a mistyped square. An interactive command that
  fails is now logged with its traceback and the session continues; a one-shot
  run ends with the error and a non-zero exit.

- **The Centaur serial dev proxy stops when a relay stops**: each direction of
  traffic runs on its own thread, and a thread that hit an error printed one
  line and exited while the proxy kept running, relaying the other direction
  only. An error that was not I/O was reduced to the same line, and a proxy
  that failed to start printed the error and exited 0. Either relay ending now
  stops the proxy and puts `/dev/ttyS0` back; an I/O error is reported as
  before, any other error raises with its traceback, and a failed start exits
  non-zero after the device is restored.

- **The endgame verifier no longer passes positions it could not check**:
  `tools/dev-tools/verify_endgames.py` printed a tablebase error as a warning
  and still counted the position as verified, so a run without network access
  reported every endgame verified and exited 0. A position the tablebase could
  not answer for is now counted as unverified in the summary and fails the
  run, and an error that is not a network or response error raises instead of
  being retried as a tablebase error.

- **The Millennium RFCOMM sniffer closes its socket when a connection fails,
  and stops filing its own errors under the board**: the socket was closed only
  after all four protocol commands, so each refused or timed-out connection
  leaked one, and any exception while querying, including a defect in the
  sniffer, was recorded as that command's protocol error. The socket is now
  closed however the test ends, only socket errors are recorded against the
  board, and anything else raises with its traceback.

- **The Chessnut, Millennium and Pegasus BLE sniffers stop filing their own
  errors under the board**: their protocol tests and connections caught any
  exception and recorded it as the board failing, and replies were parsed
  inside those handlers, so a defect in a sniffer's parser was reported as,
  for example, "Enable reporting failed" or "Protocol test error". Only
  Bluetooth and adapter errors are now recorded against the board; anything
  else raises with its traceback.

- **The e-paper widget demo starts again**: it imported `epaper` as a
  top-level package through a `sys.path` entry, which no longer resolves, and
  past that it built the status bar without an update callback and called
  chess board, analysis and game-over widget methods that no longer exist.
  Any failure was printed and the script exited 0. It also drove the panel
  through the UC8151D driver whatever glass the board has, so on V1 glass the
  init timed out on BUSY. It now runs as `python -m universalchess.epaper_demo`,
  brings the panel up through the same controller probe and replacement-panel
  setting as the board's boot, drives the board and evaluation through its
  own game and analysis state, lets the panel manager add the status bar, and
  raises on failure, so a broken widget or a panel that did not initialize
  exits non-zero with its traceback.

- **Claudia starts with the shared 16 MB Hash default**: Claudia advertises
  Hash min 32, so python-chess rejected the shared default and configure
  aborted. Spin values are now raised (or lowered) to each engine's
  advertised min/max at the EngineHandle boundary. The constrained-board
  Hash ceiling rises from 16 MB to 64 MB so 32/64 are reachable on the
  shared slider; the shipped default stays 16 MB. Raising Hash above 16 MB
  on a board under 2 GB RAM shows a memory warning on the web card and the
  board Engine defaults screen.

- **Add Account on lichess.dev no longer blames the token when Cloudflare
  blocks the board**: ``GET https://lichess.dev/api/account`` currently
  returns a Cloudflare managed challenge (HTML ``Just a moment…``,
  ``cf-mitigated: challenge``) that berserk cannot pass, so verification
  never reached Lichess and the UI said to check the token. That case is
  now ``host_blocked`` with copy that the server blocked the board and
  the token was not checked (try lichess.org, or retry later). Detection
  uses only the ``cf-mitigated: challenge`` header Cloudflare documents for
  Challenge Pages, not HTML or ``challenges.cloudflare.com`` substrings that
  change with the interstitial.

- **Lichess Elo on the e-paper clock no longer sits truncated beside the
  username**: ratings were packed into the PlayersState name as
  ``alice(1500)`` and truncated on one line under White/Black. Username and
  Elo are now separate PlayersState fields; the timed clock draws color,
  username, and ``ELO: xxx`` as three evenly spaced lines when a rating is
  present. LiveBoard still joins at the SSE edge for its single-line header.
  Compact turn mode shows the bare username only. The name/Elo column also
  stops before the seven-segment time column: drawing time after a 60px-wide
  Elo line had painted over the last digit of the rating. The name/Elo column also
  stops before the seven-segment time column: drawing time after a 60px-wide
  Elo line had painted over the last digit of the rating.

- **Original Centaur no longer says it cannot start when only
  ``settings/epaper.info`` is missing**: that file comes from the DGT SD
  data partition, and some launches do fail with Invalid epaper definition
  file without it, but Translate Mode (and some Direct Mode boards) can
  still run. The Settings notice is now an incomplete-settings warning that
  says Centaur may still run, the import Event Log matches that wording, and
  only a handoff that actually exits with Invalid epaper uses the stronger
  exit diagnosis. The notice is no longer a red alert that implies Switch
  will not work.

- **The missing `settings/epaper.info` notice appeared for a DGT build that
  never reads that file**: DGT builds differ. The build in the launch report
  behind the notice opens `settings/epaper.info`; the build on the test board
  names only `epaper_vcom.info` and compiles its panel definition in, so its
  data partition has no `epaper.info` and its launches never fail for lack
  of it. The Settings notice and the import's Event Log warning keyed on the
  file's absence alone, and told the owner of such a board to recapture a
  card whose settings had all been imported. Both now also require the
  installed `centaur` binary to name `epaper.info`; the binary is read in
  1 MiB chunks and the result is cached per file size and modification time,
  so Settings requests do not rescan it.


- **Engine-list checkboxes painted through the button border and over the
  teaser**: each Chess Engines row is a horizontal icon button with a
  checkbox and a wrapped description under the name. The description took
  vertical space first, so the leftover icon band was shorter than the
  36px checkbox; the glyph was still centered there and climbed out of the
  frame onto the label and teaser. The icon+label band is reserved first,
  the teaser keeps only what remains, and the drawn icon is clamped to that
  band (as the trailing radio already was).

- **The promotion menu ignored the sprite sheet chosen under Display > Board >
  Sprites**: the menu predates sheet selection and drew its own vector queen,
  rook, bishop and knight, and those drawers took the piece's colour and
  ignored it, so White and Black were offered the same filled pieces and
  neither matched the pieces on the board. Each button now shows the
  promoting side's piece from the sheet the board draws with, cut out of its
  square at twice the 16 px sprite size so every sprite pixel stays square.
  The selected button no longer darkens: the whole-button dither put white
  text on about 75% black and inverted the piece, so a White piece turned
  into a Black one under the cursor. Selection is shown by the piece on its
  dark square, drawn as the board draws it, while the button keeps its white
  background and black label. The vector piece drawings are
  removed. Without any sprite sheet the menu still opens, offering the pieces
  by name, and the missing sheet is logged as an error.

- **The analysis quality bar kept English move labels on a non-English board**:
  Blunder, Mistake, Inaccuracy, Good, and Brilliant were drawn from the
  classifier as-is, so a French device showed "Inaccuracy" instead of
  "Imprécision". The quality bar now localizes those five words through the
  board i18n bundles in every shipped UI language.

- **A new web build was detected two different ways, and neither followed the reload-or-prompt rule**: a page with a service worker waited for a new worker to install, poll, and take control; a page without one (an untrusted certificate) compared the script name on `/events`. `build.sh` and `deploy-to-pi.sh` stamped `sw.js` with the build time, so every publish installed a new worker and looked like a new build even with the frontend unchanged. Without a worker, a changed script name always showed the banner, even with no game. A flag stored by Reload to stop a worker reload loop was never cleared when registration failed, so the banner stayed up on the build the page had just loaded. Both paths are replaced by one: the build scripts stamp a hash of the built files other than `sw.js` into `index.html` and `sw.js`, the server sends the hash from `index.html` on disk in the `/events` snapshot, and the page compares it with its own. When they differ, the page reloads if no game is in progress and shows the banner during a game. Reload tells a waiting worker to take over and then reloads; the worker fetches navigations from the network first, so the reload reaches the new build with or without a worker. A tab that already reloaded for a build and still has the old one shows the banner instead of reloading again. The footer shows this page's build, and the build on disk when it differs.

- **A new web build reloaded the page mid-game when the tab was hidden**: the update rule treated a hidden tab as safe to reload, so switching to another window during a game reloaded the board with no banner. A game in progress now always gets the banner, and the reload happens on tap or once the game ends.

- **Changing the waveform or three-color mode could land in the middle of a panel refresh**: Display tuning changed the driver on the web request's thread while the refresh thread might be sending a frame, so one refresh could start with one waveform or channel mapping and finish with the other. The change now waits for any refresh or idle sleep in progress, and the panel is then redrawn in the new mode.

- **A website-board game resumed a move behind, then waited on the physical pieces**: playing from the board tab applies the opponent's reply without anyone moving a piece. Resume replayed that reply while the panel was still drawing the move before it, stored the unfinished picture, and left the e-paper there. It then entered correction mode because the piece scan did not match. A render that is invalidated while it is still drawing no longer becomes the cached picture, and resume asks for one more draw of the position it reached. A game whose latest stored move was played on the website board resumes at that saved position, reply included, instead of correction mode.

- **The side to move got their thinking time back on resume**: the clock on screen counts down, but the saved time was the remainder at the last completed move. The opponent, who had just moved, came back unchanged, and the side still thinking came back at the full 5 minutes. Each clock tick now stores both remainders on the game, and resume restores those.

- **Starting another game abandoned the one in progress, and a restart could bring back the wrong game**: the web New game, Set up position, Play from here, Resume of another game and Lichess start marked the running game abandoned ("*"), so it showed as Abandoned instead of In progress, and setting the pieces back to the start mid-game abandoned it too. A restart during a practice game resumed nothing, because practice games were not recorded, and a restart after leaving a game for another could resume the older game, because the session fell back to the most recent unfinished game whenever it named none. Replacing a game now pauses it: its row stays in progress, resumable from Games, and only the web Abort records "*". The board records the stored game's id each time it changes -- when the first move stores the game, and when the pieces are set back to the start -- and a restart resumes that game or nothing; the most-recent-unfinished fallback is used only when no session was ever recorded. A game left in progress by an earlier version, whose id the session did not record, is not resumed at the first restart after updating and is resumed from Games.

- **The web app polled the board several times every few seconds**: the
  navbar asked separately for background activity, Wi-Fi, Bluetooth, and
  update status, and the connectivity and updates pages asked again for
  the same things. Those snapshots now arrive on the single `/events`
  connection the page already keeps open. Each source is read once while
  a browser is connected, and only a change is sent. A board with no
  radio is not asked about that radio. Engine install progress was still
  a separate poll from every open Settings page, every few seconds even
  while nothing was installing. That dict now rides the same snapshot.
  The bar still moves every two seconds during a build, because the
  percent is computed from the clock when the sample is read; an idle
  install state does not change, so it is not sent again. The Syzygy
  card was still requesting its own status, and during a download that
  request also asked for the shared engine defaults every second. Both
  now ride the same snapshot. The table directory is listed every second
  only while a download is running; otherwise that listing waits half a
  minute, and the defaults are read every ten seconds. An unchanged
  reading is not sent. A download that started during an engine install
  stayed on the first response: later samples were ignored because their
  percent no longer matched that response, and the directory was not
  listed again until the idle wait. A running download is now reread
  within a second, and the card follows that sample's percent.

- **Settings and Positions waited on data the open page does not show**:
  opening either page blocked until one request had probed the device and
  downloaded everything. Settings held the spinner until `GET /api/settings`
  had asked systemd for the clock and NTP flags and had probed the USB
  gadget, the menu schema had walked the full timezone list, and the page
  had also fetched the engine catalog, sprites, and accounts. Positions
  downloaded every position's FEN and then mounted a chessboard for each
  tile near the viewport. `GET /api/settings` is now the ini document plus
  the UI language. The System tab reads the clock and the timezone list
  from their own endpoints; the Connectivity USB card still reads the
  gadget when that card is open. The engine catalog, accounts, agents,
  coaches, and sprites load only for the tab that shows them. The Positions
  sidebar asks for category names and counts, and only the open category's
  positions are fetched. Each tile draws a small board from the FEN.

- **The web app downloaded its script again on every page load**: the Vite
  bundle's filename changes when its contents change, and the server meant
  to let the browser keep those files. Flask's file sender marks every file
  ``no-cache`` first, and the cache policy left any existing Cache-Control
  header alone, so that rule never applied. A file under ``/assets/`` is now
  cached for a year and marked immutable. Packaged images (the icons, the
  pictures under ``/images/``, and ``/logo``) keep their filenames, so the
  build puts a hash of the file in the URL and caches that address the same
  way; a replaced picture is a new address and the old copy is left unused.
  A request without that hash still revalidates. The page shell and the
  service worker keep stable names, so those still revalidate. The live
  board picture (``/screen.jpg``) is not part of this, because the board
  rewrites it in place. The service worker serves a stored copy of a hashed
  file or a packaged image without asking the network again.

- **The display page downloaded every piece-sprite preview on each visit**:
  the six sheet pictures are generated from files whose names do not
  change, so they were left revalidating. The sprite list now carries a
  hash of each file, and the preview at that address is cached for a
  year. Replacing a sheet, including a user override, changes the hash.
  A preview requested without the hash still revalidates.

- **A move on the web board took a few seconds to appear on the e-paper**:
  the web request itself returns as soon as the command is sent. The board
  then waited out a half-second idle poll, and while a clock was running
  held the new position until the next one-second tick before asking the
  panel to draw it. The idle wait now ends as soon as the command arrives,
  and a piece move schedules the same single coalesced refresh the paused
  clock already used, so the position is not held for that tick. The
  panel's own refresh still takes as long as its waveform.

- **An update started the board and the web interface twice**: the package
  stops both services before it unpacks, then the install script started
  them again in the middle of configuration and restarted them once more
  at the end. The board beeped and painted its startup screen twice, and
  the web page dropped offline, came back, and dropped offline again. On
  an upgrade that mid-script start is skipped. The restart at the end of
  configuration, after bytecode, permissions, and nginx, is the only one.

- **Upgrades logged a failed stop of ``rfcomm.service``**: prerm still
  best-effort stops that legacy unit before unpacking, but without
  silencing stderr. When the unit is not loaded (RFCOMM runs in-process
  now), every upgrade printed
  ``Failed to stop rfcomm.service: Unit rfcomm.service not loaded.`` in
  red even though the script continued. The stop now discards stderr the
  same way postinst already did.

- **Shared Hash / Threads sliders only moved one step**: each drag
  fired a save that disabled the control, so the pointer stopped after
  one megabyte (or one thread) and the number box lagged behind. The
  thumb now follows the drag, the compact number next to it is the live
  value (still typed for an exact figure), and the POST runs only when
  the pointer is released.

- **Tablebase download 404'd on KBvKQ**: the 3–5-piece filename generator
  used ASCII order when both sides had the same number of pieces, so it
  asked Lichess for ``KBvKQ.rtbw`` (and five similar stems). Those files
  are named with the stronger extras first (Q>R>B>N>P): ``KQvKB``. The
  other 139 names already matched. A retry after this skip continues from
  the files already on disk.

- **Tablebase download failed with a generic error on a deployed board**:
  the optional Syzygy folder is ``/opt/universalchess/syzygy``, but the
  install root stays root-owned so the web process cannot create it.
  postinst never listed that directory among the runtime-writable paths,
  and a ``deploy-to-pi.sh`` board never ran that mkdir. Download then
  died with EACCES on the first file and the UI said only "Download
  failed." postinst and deploy now mkdir+chown ``syzygy/`` for the
  service user, and a folder that is still unwritable is refused with
  that reason instead of accepting the job.

- **A defect in the tablebase download read like a network failure**: the
  download thread caught every exception as a one-line warning. A network
  failure, a timeout or a full disk still is one; anything else is logged
  with its traceback. Either way the download ends as "Download failed."

- **The coach remark stays on screen while analysing on a phone**: the
  web review and live-board layouts nested the coach inside the Analysis
  box in the right-hand column. On a narrow viewport that column stacks
  below a full-width board, so stepping through moves (or tapping one in
  the move list) updated a remark that was off-screen -- the comment
  appeared not to exist. The coach is now a sibling of the board: under
  the position on a phone, stuck below the navbar while the move list
  scrolls, and in its own titled box beside the board on a wide screen.

- **Original Centaur in direct mode bounced straight back to Universal Chess
  on a stock board**: launching it ran `sudo ./centaur`, which sudoers cannot
  grant -- it authorizes a resolved absolute path, not a relative command
  under a caller-chosen working directory. On a Trixie Lite image with no
  blanket NOPASSWD rule, sudo died with "a terminal is required to read the
  password" / "a password is required", the Event Log reported "Original
  Centaur exited with code 1", and the board returned to the menu immediately.
  Boards where an operator had added passwordless sudo by hand never saw it,
  which is why it survived. Direct mode and the translate-mode held-BACK
  chord (which used the equally ungranted `sudo pkill centaur`) now go
  through one pinned helper, `scripts/uc-centaur-launch`, which the package
  grants passwordless sudo on and which performs only those two operations.
  Callers use `sudo -n` so a missing grant fails immediately rather than
  stalling on a prompt the service has no terminal to answer.

- **Original Centaur died with Invalid epaper definition file after a
  fresh import**: original DGT's `dgt_epaper.createEPaper` opens
  cwd-relative `settings/epaper.info` and treats a missing file as a fatal
  definition error. Those files live on the SD's smaller ext4 data
  partition (the original OS mounts it at `~/centaur/settings`), and the
  default capture imaged only the app partition, so a stock import seeded
  `factory.info` and nothing else. The capture now packs the data partition
  into the same upload, the importer copies those settings files, a
  re-import keeps an existing `settings/` tree, and the launch helper sets
  `HOME` to the service user's home so sudo's `env_reset` (`HOME=/root`)
  cannot redirect `~` into `/root/centaur/settings`. A board that already
  launches Original Centaur does not need a new image. A board that exits
  with Invalid epaper definition file (or whose Event Log warns that
  `settings/epaper.info` is missing) must recapture the original DGT SD
  with this capture script and import that new image -- re-importing the
  old app-only `.img.gz` cannot create the file. Settings -> Original
  Centaur shows those recapture steps when the imported tree is missing
  `epaper.info`, and Event Log rows for that warning or launch failure
  link to that tab.

- **Power-off, reboot and Original Centaur failed on Python 3.9**: the
  exit-classification helper added for the recapture steps annotated a
  parameter as `str | None`, which Python 3.9 evaluates when the function is
  defined and rejects with `TypeError`. Every caller imports the power module
  on first use, so on Python 3.9 shutting down or rebooting from the board,
  opening the System menu, launching Original Centaur, and the web app's
  Centaur-mode and return-to-Universal-Chess requests raised instead of acting.
  The annotation is `Optional[str]`, and a test now scans the package for any
  annotation Python 3.9 would reject, so the mistake fails on the newer
  interpreters developers run.

- **A failed reboot LED sweep left no trace**: a reboot from the board or the
  web app sweeps the board's LEDs first, and any failure there was discarded
  so the reboot still ran. A serial port that fails during the sweep is now a
  warning naming the error, and anything else an error with its traceback;
  the reboot runs in both cases.

- **The timed clock and the certificate pages failed on Python 3.9**: the
  timed clock spaced its colour, name and Elo lines with `zip(..., strict=True)`,
  and the certificate module defined its platform tabs as a `StrEnum`; both
  arrived in Python 3.10 and 3.11. On a Bullseye board every timed-clock
  redraw raised `TypeError`, and importing `universalchess.tls` raised
  `ImportError`, so the CA install, certificate cleanup and HTTPS settings
  requests failed, as did the USB network mode descriptions that name the
  board's `.local` address, and the legacy-CA probe listener never started
  (logged only as a warning). The clock uses a plain `zip` (its line positions
  are computed from the line count) and the tabs are a plain `Enum` (the page
  reads `.value`). Neither was caught because the CI job for Python 3.9 had
  stopped running: `ubuntu-latest` moved to Ubuntu 26.04, which has no Python
  3.9 build, and the job failed at setup. Each version now runs in the
  official `python:<version>-slim` image, as an unprivileged user.

- **A defect setting up the HTTPS certificate read like a stale certificate
  or an unwritable directory**: the certificate command run at start caught
  every exception and printed it as one `TLS: ...` line with exit status 1,
  and the check that the served certificate still names the board's hostname
  caught every exception and treated the certificate as stale. A config
  directory that cannot be written and a hostname no certificate can carry
  are still one `TLS: ...` line on stderr and status 1, and a certificate
  file that cannot be read, is not PEM, or has no subject alternative names
  is still stale with one warning. Anything else raises with its traceback.

- **A leftover player name no longer replaces the engine in the PGN**:
  The Name field is only shown for Human, but a name set there stayed on
  the slot after Type switched to Engine or Hand+Brain and overrode the
  generated label. Clock, game card, and PGN then showed the human name
  instead of the engine (or Hand+Brain mode). Those types now always use
  the generated label. Switching back to Human still restores the stored
  name.

- **Root-menu PLAY has room around the logo**: The knight and PLAY/RESUME
  are sized to fill the top row, so they crossed the 2px stroke when
  Lichess, Original Centaur, and the Positions/Settings pair each took a
  full-height unit (112px for PLAY). PLAY is now 2.4 weight and the
  others are 0.8, so the artwork sits inside the same 2px frame as the
  other rows. The board label is Centaur (one line) so the shorter row
  still fits; the web tab still says Original Centaur.

- **Selected PLAY keeps the black knight**: Selecting the top row
  inverted the horse to white on the dithered fill, so it read as a
  blob. The bitmap now stays black, the enclosed white of the face and
  neck is matted so dither cannot fill them, and a 1px white ring around
  the silhouette keeps the dither from touching the profile.

- **E-paper panel turn follows the far-side human, not Player 1 Color**:
  Player 1 Color is which colour sits at the e-paper, and the diagram
  matches those pieces. The panel used to rotate whenever that colour was
  Black, so a human sitting there saw the menu upside down, and a local
  Human on player 2 (White on player 1) never got the panel turned.
  The panel now turns 180 only when a solo human plays the other colour
  -- assigned colour on Lichess after the stream names it, slot colour
  locally, including Hand+Brain. Two humans or no human leave it facing
  player 1. Waiting splash stays facing player 1 until the stream seats
  the account.

- **The web board stayed White-at-the-bottom when the e-paper diagram
  turned**: the game state sent to the web carried no orientation, so the
  Board tab and its clock rows always drew White at the bottom. With Black
  set up at the e-paper end, a lone player seated on the far side, or a
  Lichess game that assigned the far-side colour, the web board was upside
  down relative to the diagram and to a player who had turned the board
  round. The game display now publishes the side its diagram is drawn from,
  the game state carries it as `board_from_black`, and the Board tab and
  its clock rows follow it, with the colour at the bottom listed last. A
  Lichess colour that turns the diagram after the seek reaches the web at
  once rather than with the first move, and a finished game stays drawn
  from the side it was played. Stored games on the Analyze tab keep White
  at the bottom.

- **Game-over move count was the ply count**: The result strip showed
  ``len(move_stack)`` labeled as "moves", so a Bishop+Knight mate delivered
  on White's 34th move read "67 moves". The count is now the chess full-move
  number (ceil of half-moves / 2) on the e-paper and the matching LiveBoard
  panel.

- **PLAY in the Lichess lobby returns to the board**: The key intercepted
  PLAY as a mixed Lichess start (unfinished games or a new seek), so it
  posted a seek or opened leftover correspondence instead of toggling to the
  suspended game. PLAY now leaves the lobby the same way it leaves Settings.
  Ongoing Games and Seek New Game remain the lobby's start paths.

- **Home-rank confirm starts a new local game, not a leftover
  correspondence position**: After a correspondence game, power-up resumed
  the locally saved row as Human vs Engine. Catch-up had stored the live
  FEN as the game start, so setting the pieces to the opening and
  confirming by lifting and replacing a piece restored that leftover
  instead of a new local game, and the engine was asked to move in the old
  position. Confirming the standard start now opens the standard opening
  (Chess960 still keeps the same generated array, because occupancy cannot
  tell it from standard start). A confirm during a live Lichess game
  leaves correspondence intact on the server and starts a local game from
  the Players slots; Ongoing Games on the Lichess menu is how that game
  continues. Lichess games are no longer written to the local games
  database, abandoned rows are not restored after a restart, and exiting
  correction to reset no longer fires a turn in the leftover position.
  Positions still load their configured start, including the opening.

- **Confirm Move UP/DOWN paint the highlight**: The overlay used
  ``show_menu`` during a game, which tears the clock widget down while a
  counting clock stays in clock-driven refresh. Selection redraws then
  wait for a tick that never comes, so TICK and BACK still worked (they
  do not need a paint) and the arrows looked dead. The menu widget now
  flushes immediately, and the session pauses the clock for Confirm Move,
  takeback, and draw the same way resign already does.

- **Lichess uses Player 1 Color for physical setup and e-paper rotation**:
  A Lichess pairing forced White onto player 1 and rotated the panel only
  when the assigned colour disagreed with the Players control, so a board
  set up as Black still treated the near edge as White. Player 1 Color now
  names which colour sits at the e-paper end for Lichess as well as local
  games, and that is what turns the display. Lobby Color is still the side
  posted in a seek. Ongoing-game diagrams follow the same orientation.

- **Black at the near end was not playable on the physical board**: Player 1
  Color named which colour stood at the near end, the end with the e-paper,
  and the players and the diagram followed it, but the sensors and LEDs did
  not. With Black set up there the board read every square as if White
  stood there, so lifting the piece on h8 arrived as a1 and every LED lit
  the square mirrored through the centre of the board (e7 lit d2). Piece reads, occupancy, and LEDs now turn 180° at the
  hardware boundary when Black is at the near end, set from that same
  colour when a game is built and kept for the game. A saved Black
  therefore means Black pieces at the near end, and a suspended game is not
  resumed after the colour changes because the colour is part of the
  player fingerprint PLAY compares. The Pegasus emulator reports the same
  orientation, including a board dump sent when no game is running, which
  used to be the raw hardware order.

- **Default Lichess play named lichess.org when the only saved token was on lichess.dev**:
  Empty lobby account (Default) was parsed as host org, so the wait splash
  and the seek object said lichess.org even though the stored credential
  carried ``host=dev``. Host now comes from that credential. Adding a token
  without a host is rejected instead of assuming org.

- **Leaving a correspondence game aborted or resigned it on Lichess**:
  BACK after connect offered Abort first, and starting a new seek or a
  board-reset called ``leave_remote_game``, which always aborted, then
  resigned if abort was no longer legal. On dgt-32 that ended
  correspondence ``LP30ZRnl`` (resign), ``17jya0qi`` (abort), and
  ``arD6VE0v`` (abort then resign). Correspondence is untimed; leaving now
  disconnects only, so the game stays on Lichess and can be resumed from
  Ongoing Games. BACK offers Leave instead of Abort. Resign and the
  explicit Abort action still end the game. Timed games still abort or
  resign on leave.

- **Lichess clock kept counting the mover after their ply**: Whose
  clock runs is derived from the board turn. Local games credit increment
  after a move, which notifies clock observers so the web and highlight
  switch. Lichess remaining already includes increment, so that credit
  is skipped and the previous side kept being interpolated until the next
  tick or remaining snapshot. Clock observers now fire on the turn
  switch itself. An empty gameFull is recorded as the opening snapshot
  so the echo of our first ply is not caught up, and ``configure()``
  drops a leftover engine-move hand-off so a prior engine game cannot
  keep charging the human after they move.

- **Lichess remaining charged the opponent until their ply was transcribed**:
  ``wtime``/``btime`` were applied while the clock still followed the board
  turn. The opponent's ply is pending on the physical board, so that
  turn is still theirs, and they were charged for transcription (network
  delay is already in the snapshot). Remaining and whose clock Lichess
  started now come from the same packet: remaining snaps, and the move
  list names the side that ticks immediately.

- **An opponent piece moved out of place during a Lichess wait did not
  enter correction**: That colour is to move, so lifting their piece
  looks like a legal start, and occupancy that matched a legal layout
  (a pawn nudged e7-e5) was accepted as a local ply. When the server
  later sent a move, from-to LEDs replaced any remaining mismatch; playing
  that ply left correction comparing to the pre-move board, which asked
  to put the correctly moved piece back and never pointed at the piece
  that was actually out of place. Waiting for engine or Lichess now
  enters correction on a mismatched PLACE, a pending ply holds its LEDs
  until the board matches, and transcribing the indicated ply while
  another piece is still wrong applies that ply so remaining guidance
  follows the new position.

- **Lichess player labels were reversed or missing**: gameFull usernames
  were applied to the clock and LiveBoard, then slot remap overwrote them
  with Human vs the local Lichess account, so the opponent sat on the
  wrong side and the local username appeared as the opponent. Names were
  also dropped when the payload used ``username`` or ``id`` instead of
  ``name``, or an AI had only ``aiLevel``. Labels now keep the Lichess
  white/black names (rating omitted when there is none), match colour
  case-insensitively, and the ongoing-game list reads opponent name and
  colour the same way.

- **Centered e-paper text with a line break sat the short line off-center**:
  ``Overflow.FIT`` keeps wrap off when each explicit line already fits, then
  painted the whole string in one ``draw.text()``. PIL left-aligns
  newline-separated lines to the same x, so splash copy such as
  "Loading" / "Challenge..." (and "Waiting for" / "opponent...") put the
  short line under the left edge of the long one. Each line is now given
  its own origin, the same path word-wrap already used.

- **A connected DGT/Millennium/Chessnut app fought the board's own game**:
  occupancy went to the app and to GameManager, so two clocks ran, every
  move entered correction then left it, and LEDs from the app were blanked
  by the board. Once the app's protocol is recognised, the board still
  records the moves played (so play continues when the app leaves) but it
  pauses the e-paper clock, skips the post-move occupancy check, and drives
  no LEDs outside correction. A client that connects without speaking
  Millennium, Pegasus, or Chessnut leaves the board refereeing its own game. On disconnect the original
  engine is restored before the next move is requested, and correction runs
  only if the pieces no longer match the recorded position. A timed clock in
  an unfinished game resumes from the frozen remainder, with no increment
  credited for the moves the app played; a finished or untimed game's clock
  stays stopped.

- **The board recorded moves the connected app never played, and nothing
  guided the pieces back**: the app's seat took any legal move made on the
  board, so moving HIARCS's pawn c7c6 where HIARCS had lit c7c5 entered the
  board's game, HIARCS never played it, and the two games went apart.
  Correction was switched off for the whole session, so no LEDs showed which
  piece was wrong. The app's seat now takes its move from the app's lights,
  as an engine seat takes its engine's move: the move the app lights is the
  one waited for, transcribing it plays it, and a different move, or a move
  made before the app has lit one, enters correction with its guidance LEDs.
  The first move lit in a ply is kept until that ply is played, so HIARCS
  echoing a lifted square or blinking a refused destination does not replace
  it. A lit promotion carries no piece, so playing it asks for the piece on
  the e-paper. The user's own legal moves are recorded as before. While the
  board's guidance is showing, the Millennium, Pegasus and Chessnut
  emulators hold the app's LED commands and paint the latest one with the
  first piece event after correction ends.

- **Playing Black in a connected app refused every move the user made, and
  the e-paper stayed facing White**: no Millennium, Pegasus or Chessnut
  message says which colour the app plays, so the app's seat was always the
  colour of the engine it replaced in the board's setup. With the setup
  Human White against an engine on Black and the user on Black in ChessLink,
  the app's White moves went through the user's seat, and each Black move
  the user made was refused into correction as a move the app had not lit.
  The e-paper took its orientation from the setup alone, so it never turned
  for the user on Black. The app lights only its own moves, so a full move
  lit for the side that is not the app's seat now moves the app to that
  side and the user's player to the other. An app on Black lights nothing
  until White has moved, so in a game with no moves a legal opening made on
  the board for the app's seat before the app lights anything moves the app
  to the other colour and is played as the user's move; with the seat left
  on White from an earlier game, every White move was refused and no game
  could start. ChessLink echoes the squares of
  lifted pieces, so lights that are exactly the pieces off the board move
  nothing, even when two of them make a move: the queen on d1 and the king
  on e1, lifted for Kxd1, light e1d1 for White. The e-paper turns to the
  colour the user plays whenever the app's seat changes, and back to the
  setup's orientation when the app disconnects, when the setup's players
  also return to their own colours.

- **Correction mode played a legal layout for a side still waiting for its
  move**: outside correction, a legal layout made for an engine, Lichess or
  connected-app turn before that move arrives is refused, but correction
  mode accepted the same layout with no such check. In a ChessLink game the
  user's d7d5 for the app's seat entered correction, and setting the pawn
  down on d5 again recorded d7d5 though the app had never played it.
  Correction now accepts a matching layout as a move only on a turn whose
  player forms its own moves from the board.

- **Correction stayed on after the opponent's move was completed from it**:
  when a wrong move for an engine, Lichess or connected-app turn was moved
  on to the square that player asked for, the board played the move but
  kept correction on until the next move was accepted, and the Millennium,
  Pegasus and Chessnut emulators held back the app's lights for that time.
  Playing the waited-for move from correction now ends correction.

- **An opponent's capture did not play when its pieces were lifted before it
  arrived**: a capture plays from the board once its captured piece has been
  lifted, but only lifts made after the move was waiting counted. With both
  pieces already in hand while an engine was thinking or a Lichess reply was
  on its way, the arriving move entered correction and setting the piece
  down on its square did nothing until a piece was lifted and set down
  again. Pieces of the move already off the board now count as lifted.

- **The board drew ChessLink's echo of two lifted pieces as a move, and lit
  nothing for one**: ChessLink lights the squares of the pieces the user
  lifts. The Millennium emulator turned the LEDs off when one square was
  lit, so lifting d2 showed nothing, and drew any two lit squares from-to, so
  lifting the queen on d1 and the king on e1 lit d1 to e1 like a move. Every
  square the app lights is now lit, and two are drawn from-to only when they
  are not exactly the lifted pieces.

- **The board drew a Millennium app's move backwards**: the from-to arrow
  took its direction from the order the emulator lists lit squares, file by
  file from a1, not from the move, so ChessLink's g8f6 ran from f6 to g8 and
  every Black pawn push ran up the board. A straight two-square move such as
  e7e5 also lights the square between, so it showed as three squares with no
  direction. The arrow now runs from the source to the destination of the
  move the lights decode to.

- **With the DGT app, the user's moves were marked on their source square
  while the app's were marked on their destination**: during an app session
  the board wrote no LEDs for a move the user made, leaving the mark to the
  app. The DGT app pulses the move's source, then its destination, then
  turns every LED off within about 40 ms, so the source was what stayed in
  view. The app's moves ended with the board's own flash on the landing
  square once their pieces were moved. Every move made on the board now ends
  with that flash, in a session or not. Lights only on squares the last
  move touched (its from and to, a castling rook's squares, an en passant
  capture's square) are an echo of a move the board already shows, so the
  Millennium, Pegasus and Chessnut emulators no longer paint them over the
  flash. ChessLink's light on a lifted piece is still painted when the piece
  stands on such a square.

- **After castling against a connected app, the app's reply never showed on
  the board**: the board records a castle as soon as the king lands, so a
  Chessnut reply lit before the rook moved found the rook out of place and
  entered correction, whose guidance replaced the reply's lights. Placing
  the rook ended correction, but nothing repainted the reply, because only
  commands that arrived during correction were held, and Chessnut sends a
  steady indication once. When the rook completed the castle without a
  stray placement first, the castle path also returned before correction
  could see the board matched, so correction stayed on until a later move.
  Placing the castling rook during correction now ends correction once the
  pieces match, and the Millennium, Pegasus and Chessnut emulators repaint
  the app's latest lights after any correction that started since they
  were painted.

- **The e-paper and web clocks showed the board's frozen times while a
  DGT/Millennium/Chessnut app kept the game's clock**: the board's clock is
  paused for the session, and none of the three protocols carries a clock
  command (HIARCS over Millennium sends only LED, status and EEPROM writes),
  so the times on the panel and the website never matched the app's. While
  an app is connected the e-paper shows whose turn it is with "Clock on
  app" under it, the web clock shows the same note in place of times, and
  the web game-over panel lists no final times. The times return when the
  app disconnects.

- **The web kept showing Millennium after the chess app was gone**: the
  board only cleared the chess-app link on GATT ``StopNotify``. BlueZ often
  drops the ACL or resumes LE advertising without that call, and
  Connectivity's Disconnect only listed paired devices, so an unpaired
  HIARCS host (e.g. NAUTILUS) had no control and left ``emulator=millennium``
  on the status card. The board now ends the BLE chess session when
  advertising resumes after a pause or when the bound BlueZ peer (or the
  last Connected device, if no peer was bound) disconnects, keeps the peer
  across the board_app re-record, and Connectivity's Connected app row has
  Disconnect.

- **A Bluetooth chess app that came back after a dropped link got no replies
  from the board**: when an app connected, the board cleared the
  notification subscription of the other emulated boards' reply
  characteristics, on the assumption that every app subscribes again when
  it returns. BlueZ keeps a bonded device's subscription across a dropped
  link and calls neither StopNotify nor StartNotify, so an app that had
  used Millennium before Pegasus (or the reverse) came back to a board that
  dropped every reply without a log line: HIARCS and ChessLink repeated the
  version request for minutes, and the DGT app stopped after asking for the
  serial number and reported "Unexpected Error". The subscription is now
  changed only by BlueZ's StartNotify and StopNotify; a StopNotify from a
  board the app in session is not using no longer ends that session; and a
  reply to an app that is not subscribed is logged as a warning naming the
  app and the size of the dropped reply.

- **The DGT app's battery request went unanswered, and an LED on c2 was
  taken for one**: the Pegasus emulator listened for the battery request on
  `0x32`, but the DGT app sends `0x4C` (as the Pegasus simulator and sniffer
  built from a real board define it), so the app waited on a reply that
  never came. A short Pegasus command is acted on as soon as its byte
  arrives, so `0x32` inside an LED packet -- square 50 in Pegasus order,
  which is c2 -- sent a battery status and did not light the square. The
  battery request is now `0x4C`, and an LED packet naming c2 lights it.

- **Starting a new game when a chess app connected mid-game left the app
  talking to nothing**: answering "New Game (pause current)" tore the game
  down and built another, whose emulators had never seen the app's
  handshake, so the app waited on reports the board never sent and the
  board put its engine back in the app's seat. The new game now starts in
  place, as one does when the pieces are set to the start during a
  session: the current game is paused, the board returns to the starting
  position, the game screen replaces the question, and the app keeps its
  seat and session.

- **A chess app connecting at the start of a game was asked to pause a game
  with no moves**: the question appeared whenever the game screen was up, so
  an app that connected over the starting position, before any move, got
  "New Game (pause current)" for a game with nothing to pause, and had to
  answer it before the app was given the board. The question is now asked
  only once a move has been played; before that the app is handed the board
  directly.

- **A chess app that connected mid-game took the game while the board was
  still asking about it**: recognising the app's protocol handed it the
  game at once, so with the question on screen the app's seat was already
  swapped in and moves made on the board went to the app -- a move played
  and taken back before answering reached HIARCS. The board now holds the
  game until the question is answered. The app's handshake is still
  answered meanwhile, so it does not time out, and a disconnect during the
  question ends the hold so the next app is handed the board as usual.

- **Answering the mid-game question after the app had disconnected stopped
  the engine**: the answer still handed the game to the app, so the local
  controller was stopped for an app that was gone, the engine never moved
  again, and the clock the question paused stayed paused. An answer given
  after the app left now keeps the game with its opponent and resumes the
  clock; New Game no longer clears the clock's menu pause on its way out, so
  the kept game can resume it, and the new game's clock reset clears it.

- **Home-rank setup at a local opening did nothing**: matching start was
  always treated as board catch-up (meant for a Lichess seek that connected
  before the pieces were set). After takeback to ply 0 -- or never moving --
  the clock kept running and the double-beep reset never fired; after a flag
  at that same start, every later move was refused as after game ended.
  Physical start now resets whenever occupancy is start unless a remote
  rebuild-on-new-game session is still in progress at ply 0. The database
  forfeit or resign result is left alone; only in-progress rows become
  abandoned.

- **A HIARCS (or other app) new game left the Centaur in midgame correction**:
  when the app started a fresh game and the pieces were already at home ranks,
  disconnect hand-back and the post-web-play resync still entered correction
  toward the leftover midgame shadow, so the board never opened that new
  game. Occupancy at start now resets the shadow to the opening instead of
  guiding pieces back to the old position.

- **The board never took over when a DGT/Millennium/Chessnut app
  disconnected on its own move, and touching a piece then left the game
  stuck in correction**: the engine set aside for the session kept a reply
  it had computed before the app connected, and is told none of the app's
  moves. Seated again, it ignored the request to play ("already have a
  pending move"), and the board treated that old reply as the move still to
  make: lifting any piece entered correction, and putting it back tried to
  play the now-illegal reply, which aborted the place before correction
  could end. A stopped engine now discards its pending move and any search
  in flight. Separately, a resumed game whose pieces did not match the saved
  position kept move requests suppressed for the rest of the game, so the
  hand-back on disconnect never asked the side to move; suppression now ends
  when the saved moves are replayed. The hand-back also asks for no move in
  a game already ended by resignation, agreement, or time.

- **An engine reply that came back at once was lit but refused when
  played**: the engine starts thinking when the opponent's move hands it the
  turn, and the notice of that same move reaches it a moment later. The
  notice cleared the engine's pending move unless a search was still
  running, so a reply that was already back -- an only legal move such as
  Drawfish's Kh2-g1 returns in milliseconds -- was dropped. Its LEDs stayed
  on, but the board no longer had a move to expect, and each transcription
  of it beeped and entered correction mode. A pending move now survives
  while the engine is still to move and is cleared once its own move is
  played.

- **Each app disconnect left another game thread and database session
  running, and logged "Black player failed to start"**: re-activating local
  play subscribed to the game again, starting a thread with its own
  database session while the previous one kept running, and tried to start
  players that were already running. Local play now subscribes once, and
  only players that are not yet running are started.

- **Playing on the website's board with a DGT/Millennium/Chessnut app
  connected stalled on the app's reply**: in local play a web drag lets the
  engine reply at once, leaves the pieces out of sync, and the next touch of
  a real piece enters correction. With an app connected the app's reply only
  lit LEDs and waited for a physical move, touching a piece never entered
  correction, the touch went to the app as a move, and the DGT app never
  heard about the web move at all because Pegasus reports physical lift/place
  events only. The web board now takes the place of the physical board: a
  web move is reported to the app as the lift/place events a board would
  send, and the app is told the game's occupancy rather than the stale
  pieces. When the squares the app lights name exactly one legal move for
  the app's seat, it is played immediately. Millennium lights are read
  through their corner LEDs, so a two-square straight move such as e7e5 or
  castling is not mistaken for three squares. A promotion is shown as the
  web's blue arrow without a piece, because the lights carry none, so
  dragging the pawn opens the web board's promotion picker. A hint for the
  user's own move gets the same arrow. The first touch after web play
  enters correction even with the app connected, with its LEDs on the
  board, and the app sees no physical events until the pieces match the
  game again.

- **A failed board read reached the DGT app as an empty board**: when the
  Pegasus emulator could not read occupancy for a board-dump request, it
  sent 64 empty squares, which the app takes as every piece lifted from a
  real board. No dump is sent when occupancy is unreadable, so the app is
  never told about a position that was not read.

- **Web Lichess lobby hid nothing when no accounts were saved**: Settings →
  Players still drew Rated, Ongoing Games, Challenges, and Seek New Game
  against an empty store, so the card offered play controls that cannot
  run and a no-token empty state that told the user to add an account
  while Accounts was already on the card. Those rows now appear only
  once a Lichess login exists. A failed or unauthorized account list is
  not treated as empty, so the rows are not buried behind a false
  "add an account" state. The board lobby is unchanged.

- **Display tuning disappeared when the panel was the thing that needed
  tuning**: the Settings card hid itself unless the board had already
  reported an initialized controller, so a failed init, a board still
  coming up, or a GET that did not land left no way to pick a waveform
  for the next boot. The card is always shown. With no live controller
  it lists every profile (UC8151D and SSD1680) and saves the selection
  for the next start; live apply remains best-effort when the board is
  running.

- **`deploy-to-pi.sh` aborted with "Cannot reach" on a board that accepted
  password SSH**: the sudo-NOPASSWD probe uses `BatchMode=yes`, which
  exits 255 both when the host is down and when the key is not in
  `authorized_keys`. Interactive `ssh pa@orangepizero2w.local` prompted
  for a password and logged in; the deploy treated that 255 as
  unreachable and never offered a prompt. A BatchMode 255 whose stderr
  contains `Permission denied` now takes the existing TTY staging path
  so rsync and `ssh -t sudo` can ask for a password. Connection timeout,
  refused, and host-key failures still abort.

- **`deploy-to-pi.sh` left the nginx site and systemd units at the last
  `.deb` install**: the deploy synced only `/opt/universalchess`, so a
  board updated by deploys ran new code behind an old
  `/etc/nginx/sites-available/universal-chess-web`. The plain-HTTP
  listener 301'd `/api/tls/legacy` and `/cert-cleanup` to an HTTPS origin
  the browser did not trust yet, and the install page showed the generic
  legacy-CA notice instead of the trust warning. The deploy now stages the
  nginx site and `/etc/systemd/system` units in the SSH user's home and
  installs them as root before the restart (`daemon-reload`, then
  `nginx -t` and a reload). A site nginx rejects is restored to the
  previous file and the deploy exits 5 without restarting. Units are added
  or updated, never deleted. The packaged app units say `User=pi`, which
  postinst rewrites to the board's user; the deploy applies the same
  rewrite using the user the installed `universal-chess.service` runs as,
  and changes nothing when there is no installed unit to read it from.
  Skipped with `--no-elevate`, `--dry-run`, and `--check`.

- **Installing the package on Armbian failed at "Installing python
  packages"**: the postinst builds `/opt/universalchess/.venv` with
  `python3 -m venv`, but nothing declared `python3-venv`, which is where
  Debian keeps `ensurepip` and the bundled pip wheel a new environment is
  seeded from. Raspberry Pi OS ships it in the base image, so the omission
  was invisible there; on an Armbian trixie image the step aborted with
  "ensurepip is not available", the postinst exited non-zero, and
  universal-chess was left half-configured with no venv for the service to
  start from. `python3-venv` is now a declared dependency, unversioned so it
  tracks whichever interpreter the Debian release makes default.

- **An install that failed once could not be repaired by installing what it
  was missing**: the postinst skipped building `.venv` whenever
  `.venv/bin/python` existed, but `python3 -m venv` links the interpreter
  into place before it runs ensurepip. A create that aborted at ensurepip
  therefore left a directory that satisfied that test permanently, and every
  later install skipped creation and died one line further on with
  `.venv/bin/pip: No such file or directory` -- with nothing to do but delete
  the directory by hand. Creation is now decided by both tools the install
  actually runs out of the environment, the interpreter and pip, so a
  half-built venv is completed on the next install instead of being mistaken
  for a working one.

- **A dpkg repair that could not launch blamed systemd-run**: when
  Universal Chess itself is pending configuration, the repair of an
  interrupted dpkg runs `sudo -n systemd-run` so it survives the service
  restart. A missing `sudo` was reported as "systemd-run not available",
  and both that and a refused launch were errors, although the engine
  install goes on and its apt step reports the real failure. They are
  warnings now, and a missing `sudo` is named as such.

- **`<hostname>.local` did not resolve on Armbian, so the web UI was
  unreachable under the name its certificate covers**: nothing declared an mDNS
  responder. Raspberry Pi OS ships `avahi-daemon` in its base image, so the
  omission was invisible there; Armbian Minimal carries only essential packages
  and does not include it, leaving a board that answers on its address but to no
  name. The consequences reach past convenience: the server certificate's
  Subject Alternative Names are derived from `<hostname>.local`, so it was
  issued for a name no client could look up, and the install procedure directs
  users to `http://<hostname>.local/` for the web interface. `avahi-daemon` is
  now a declared dependency, which apt installs on Armbian and which is already
  satisfied on a Raspberry Pi.

- **Orange Pi Wi-Fi status and Scan used Raspberry Pi OS tools Armbian
  does not ship**: the web UI and e-paper reported disconnected (and Scan
  returned nothing) while wlan0 was associated, because status called
  `iwgetid`/`iwconfig` and the privileged helper ran `iwlist`. Armbian
  puts `iw` in `/sbin` and does not install `wireless-tools`. Status now
  reads `iw dev wlan0 link` (and finds `rfkill` in sbin), and Scan falls
  back to `iw dev wlan0 scan` and parses BSS blocks. `iw` is preferred, not
  required: wireless-tools remains the fallback for the SSID, signal and band
  wherever `iw` is absent or answers incompletely, so the substitution cannot
  turn into the same defect pointed the other way. Signal strength on both
  images is now the one dBm-to-percent mapping (-90 dBm = 0%, -30 dBm = 100%)
  the `iwconfig` path used, instead of each caller deriving its own.

- **A hard-blocked Wi-Fi radio was shown as enabled**: the rfkill check looked
  only at the soft block, so a radio blocked in hardware read as on. The status
  bar showed Wi-Fi available and every connect attempt failed with nothing to
  explain it. Both block kinds now count as disabled. In the other direction,
  a board where the block state cannot be determined at all -- no `rfkill`
  binary, or no rfkill entry for wlan -- is reported enabled rather than
  disabled: neither of those says the radio is switched off, and whether the
  board has a radio is answered separately by the wireless-capability probe.

- **A switched-off Bluetooth radio was shown as disconnected on Orange Pi**:
  the status bar's Bluetooth check ran its own `rfkill` from the PATH, which
  on Armbian does not include `/sbin`, and called the radio enabled whenever
  that failed. It now uses the same check as Wi-Fi: `rfkill` is found in sbin,
  sysfs answers when `rfkill` cannot, and the result follows the rules above
  for both block kinds and for a block state that cannot be determined.
  - A defect in a battery, Wi-Fi or Bluetooth poll was one debug line, so the
    battery level or a radio indicator froze with nothing in the board's log.
    It is logged with its traceback, and polling continues.
  - A check of the dhcpcd notification file every 10 seconds, whose result
    nothing used, was removed.

- **The board's Bluetooth readout took the adapter address from a different
  source than the web card**: opening the readout ran `rfkill list bluetooth`
  and `hciconfig hci0`, discarded the rfkill result, and showed the MAC only
  when `hciconfig` ran and printed one. The web card reads the address from
  BlueZ over D-Bus, so a board where `hciconfig` was missing or failed showed
  no MAC on its own screen while the web card showed it. The readout now reads
  the address from BlueZ the same way, and the board's radio switch calls the
  `bt-admin` toggle the web endpoint uses instead of a separate copy of it in
  the e-paper package.

- **The board's Bluetooth menu and the web Bluetooth card judged the radio by a
  different check than the status bar**: they ran their own
  `rfkill list bluetooth`, called the radio enabled whenever "Soft blocked: no"
  appeared, and called it disabled whenever `rfkill` could not run. A
  hard-blocked radio read as enabled in the menu and on the card while the
  status bar showed it off, and a board where `rfkill` failed showed Bluetooth
  disabled in the menu while the status bar showed it on. Both now use the
  status bar's check, which counts both block kinds and reads sysfs when
  `rfkill` cannot answer, and the web card reads it once per request instead
  of twice.
  - A defect while reading the adapter identity, listing paired devices or
    scanning for keyboards was a warning and an empty result, the same as
    BlueZ being unreachable. Only a failed D-Bus request is treated that way
    now, including an adapter that refuses to start discovery; a defect
    raises. A `bt-admin` toggle that cannot be run or times out is logged as a
    warning, not an error, and a defect in the web's request for a fresh
    Bluetooth status raises instead of being discarded.

- **A defect deriving the board's Bluetooth name at boot was indistinguishable
  from BlueZ not answering**: reading the adapter MAC for the
  `Universal Chess <tail>` alias caught every exception as one warning line,
  and logged nothing when no logger was passed. BlueZ not answering is still
  a warning; any other failure is logged with its traceback. Both still fall
  back to the device name so Bluetooth comes up.

- **A defect while scanning for or pairing a Bluetooth keyboard was reported as
  an ordinary BlueZ refusal**: a failure setting the discovery transport filter
  was one warning and the scan carried on, and a failure checking whether a
  timed-out pairing had bonded was a debug line followed by "Pairing failed".
  BlueZ refusing either call is still handled that way; any other failure
  raises. The board's keyboard scan and its Pair Keyboard action log it with
  its traceback, and the web keyboard scan request fails instead of listing no
  keyboards.

- **A defect reading a Bluetooth keyboard was logged as an unreadable device,
  or without a traceback**: the reader thread caught every exception from
  listing, opening, querying and closing `/dev/input` nodes and logged it at
  debug as a node it could not read, and a failure in the key handler or the
  keyboard-connected callback was one error line. Only an `OSError` from those
  device calls is skipped now, as a node that vanished or cannot be opened. Any
  other failure stops the reader with its traceback in the log, and a failure
  in either callback is logged with its traceback while the keyboard continues
  to be read.

- **Defects in BLE status tracking were logged as BlueZ refusals, or not at
  all**: three handlers in the BLE manager caught every exception.
  - Subscribing to BlueZ's status signals logged any failure as one warning
    line. The bus refusing a subscription is still a warning, and BLE still
    starts. Any other failure is logged with its traceback, and BLE still
    starts.
  - Reading a newly connected device's name treated any failure as the
    device being gone and listed it under its address. Only a D-Bus error
    does that now. Any other failure leaves the device off the status, and
    dbus-python logs it with its traceback.
  - Recording that BlueZ released an advertisement logged a failure at
    debug. It is now logged as an error with its traceback.

- **A failure publishing the Bluetooth status left nothing in the log**:
  every status change is broadcast to the web and passed to in-process
  observers (the open Bluetooth menu, which redraws on each change), and a
  failure in either was discarded without a log line. Both are now logged
  with their traceback. The status change still lands, and the observers
  after a failing one are still notified, through the same observer
  dispatch the game and clock state use.

- **A defect mirroring the board's state to the web was a debug line**: the
  board pushes its Bluetooth pairing prompts, Chromecast, battery, and clock
  state to the web, records a connected chess app in the Bluetooth status,
  and saves the ticking clock with the game each second. Each caught every
  exception and logged one debug line with no traceback. The socket send
  already reports a missing or failed listener without raising, so what
  reached those handlers was a defect, such as a value the web message cannot
  carry. The pairing broadcast and the client-link record log it with its
  traceback and go on, so pairing and the app's handover to a game still
  complete. The battery, clock, and clock-save handlers raise it to the state
  observer or web request that called them, which logs it with its traceback
  and keeps the clock running.

- **A defect in one web board command restarted the board**: commands from
  the web (set up a position, abort, new game, a web move, resume, reset
  settings, ...) are applied on the main loop, which ends the app on any
  exception, so the service restarted and the game in memory was lost. A
  defect in a command is now logged with its traceback and the board stays
  where it was, as the board's own menu does for the same actions. Aborting
  the running game before a web command no longer reduces a defect to a
  warning and starts the next game over it; the abandon's database write
  already logs its own failures. A web position with an invalid FEN, and a
  review page's analysis request whose game cannot be read or written, are
  now warnings instead of errors.

- **A defect launching Original Centaur, or taking the panel back after it,
  had no traceback**: the launch logged any failure as one error line, and a
  failure to take the panel back as one warning line, so a defect in either
  could not be traced to where it was raised. Both are logged with their
  traceback, and the board still returns to Universal Chess. A Centaur binary
  the system cannot start, a display shim that cannot be built, and a BLE
  client that drops while a message is sent are warnings instead of errors;
  a launch failure still goes to the Event Log.

- **Turning Wi-Fi off did not survive a reboot**: the Connectivity switch
  ran `rfkill block wifi`, a kernel soft-block held only in RAM. On
  Raspberry Pi OS, NetworkManager keeps its own `WirelessEnabled=true` and
  unblocks the radio when it starts; on Armbian the Wi-Fi driver often
  registers after systemd-rfkill has already run, so the block is never
  restored. Disable now records the preference, turns NetworkManager's
  radio off when `nmcli` is present, and a boot unit reapplies the block
  after wlan0 and NetworkManager have started. Enable clears that
  preference. A board that has never used the switch is left on.

- **Orange Pi Wi-Fi Connect used NetworkManager on an image that has
  none**: Scan and status work via `iw`, but Connect still called `nmcli`.
  This Armbian image uses systemd-networkd plus wpa_supplicant, configured
  by netplan. NetworkManager is not installed and must not be: it fights
  networkd. The privileged helper now writes
  `/etc/netplan/60-universal-chess-wifi.yaml` and runs `netplan apply`
  when `nmcli` is absent (passphrase on stdin, never on argv). Raspberry
  Pi OS still uses `nmcli`. Saved and Forget use the same netplan file.

- **Orange Pi reported a V2 e-paper panel when none was present**: the
  libgpiod backend claimed BUSY as a floating input. Allwinner GPIO inputs
  default to pull-up, so a disconnected pin reads HIGH, which the UC8151D
  driver treats as idle and reports as a working V2 panel. A fitted V1
  panel already overrode that pull-up by driving idle LOW, so the UC8151D
  probe timed out and SSD1680 was selected; the false V2 is the undriven
  pin, not a fitted idle V1. After a no-panel boot the status file then
  hinted UC8151D, so the next probe started on V2. The Pi path already
  pull-downs the same line (`gpiozero.InputDevice(pull_up=False)`);
  libgpiod now requests `Bias.PULL_DOWN` so a floating BUSY reads LOW and
  the UC8151D probe times out instead of succeeding.

- **Orange Pi let go of the e-paper RST and DC lines whenever the panel went
  to sleep**: `module_exit(cleanup=False)`, which panel sleep and shutdown
  call, closes SPI, drives RST and DC low and keeps the lines claimed on the
  Raspberry Pi; only a hand-off to another process passes `cleanup=True` to
  free them. The libgpiod backend ignored `cleanup` and released the lines
  on every exit, leaving RST and DC to whatever the kernel does with a freed
  line. It now drives both inactive and keeps the claim unless `cleanup` is
  set. A later `module_init()` releases the claim before taking it again, so
  waking the panel is unchanged.

- **An empty e-paper connector was reported as a working panel**: `init()`
  succeeded whenever BUSY was already at that driver's idle level. Neither
  controller is readable over SPI, so the wait never required the pin to
  move. A disconnected BUSY with pull-down sits LOW (SSD1680 idle), so both
  a Pi and an Orange Pi after the pull-down alignment reported V1
  "Panel initialized and responding." A disconnected pin with pull-up sits
  HIGH (UC8151D idle) and reported V2. The first `init()` on an instance
  now requires BUSY to leave idle after the command that must busy a fitted
  panel (UC8151D POWER ON, SSD1680 SWRESET, IL3820 power-on). An empty
  connector fails that probe; a later `init()` on the same instance (live
  waveform change) does not, because POWER ON on an already-powered panel
  may not pulse BUSY.

- **A settings file that was not text stopped every setting from being
  read**: a corrupt `centaur.ini` is restored from the bundled defaults, but
  only corruption that `configparser` itself reports (such as a zero-filled
  file) was recognized. A file holding bytes that are not UTF-8 raised
  `UnicodeDecodeError` out of every settings read, including those at startup.
  It is now restored like any other corrupt file. Defaults that are not text
  are ignored instead of raising: a corrupt live file is then reset to empty,
  and a missing key reads as the caller's fallback.

- **A setting containing `%` was never saved, and a failed save was reported
  as saved**: the settings file was parsed with `configparser`'s
  interpolation on, which rejects `%` in a value, so a player name like
  "100% Bobby" or a menu entry with a percentage was silently dropped and the
  menu position through it was lost on the next launch. Values are now stored
  verbatim, as every other config file the app parses already was. A write
  the filesystem refused was logged while the save still reported success;
  the save now returns failure, including when the temporary file cannot be
  created.
  - Clearing a section parsed the file without the corrupt-file recovery and
    reported a corrupt file as a failed clear. It now reads the file the same
    way every other settings call does.

- **Every step through the board's menus told the web pages to reload their
  settings**: the menu position was saved as two separate settings, each
  announced to web clients as a settings change, so moving through a menu on
  the board made every open page refetch all of its settings twice, and cost
  two writes of `centaur.ini` with an fsync each. The menu position and the
  session snapshot used to resume after a restart are now saved in one write
  each, which no page is told about; no page shows either. A refused write
  saves none of the keys, so a path and its indices cannot be saved out of
  step.

- **Menus forgot where their cursor was**: each menu's cursor was kept as an
  index beside its level of the menu path, and leaving a menu removes that
  level, so the cursor went with it. The main menu always opened on PLAY, and
  Settings, Lichess, Display, Sound, Connectivity, Engines and every other
  menu opened on their first row each time they were entered. Only the menus
  built from the catalog (Display, Sound, Connectivity and the rest) saved
  their cursor as it moved, so pressing PLAY to go to the game and PLAY to
  come back reopened those where the cursor stood, while the main menu,
  Settings, Positions, Lichess, Engines and Accounts lost it. Positions kept
  its category only until a restart, and opened a category's positions on the
  first one unless a position game had just ended. Every navigation menu now
  reopens on the row its cursor was last on, however it was left -- backing
  out, PLAY, a long press to shut down, a lifted piece or a connecting app --
  in the same run and after a restart. One memory keeps the row of every menu
  by its name, saved beside the menu path on every cursor move, and replaces
  the per-level indices: an index named whichever row took the old one's
  place when Lichess, the custom time-control rows, paired devices or
  installed engines came and went. A row no longer shown opens the menu on its
  usual starting row. Confirmations still open on Cancel, option lists on the
  current value, and the screens for one engine, device or player on their
  first row.

- **A lost settings file or a refused save left no traceback**: a corrupt
  `centaur.ini` replaced from the defaults, defaults that were corrupt or
  unreadable, a config directory that could not be created, and a save the
  filesystem refused were each logged as one error line carrying the
  exception's message. Most callers of a save ignore its result, so that line
  is the only record of a lost setting, and it did not say which call failed
  or where the parser stopped. Each is logged at error with its traceback.

- **A board with no working e-paper panel restarted in a loop instead of
  running headless**: when neither controller initialized, display boot
  recorded "Not responding" and returned no display Manager, as intended.
  The board service then found no Manager and retried on its own with the
  default UC8151D driver -- the controller boot had just probed, ignoring the
  chosen panel and the V1 fallback. That retry raised the same initialization
  error outside any handler, so the service exited before BLE, RFCOMM or the
  game loop started, and systemd restarted it 3 seconds after each exit
  (`Restart=on-failure`), each pass running the full panel probe again. Boot now hands the board the Manager
  whose panel did not initialize. It keeps every screen's widgets and paints
  nothing, so play on the squares, the web app and the chess apps keep
  working without a panel. The retry is gone. A Bluetooth pairing request is
  still refused at once when no panel initialized, because the Pair/Reject
  prompt cannot be seen. A display-tuning change on such a board is saved for
  the next boot rather than applied to the dead panel.

- **The remote view showed no screen, or an old one, on a board running
  headless**: the board-control panel's screen is `/screen.jpg`, which serves
  `web/static/epaper.jpg`, and that file was written only after a frame reached
  the panel. A board whose panel did not initialize returned from every draw
  before rendering, so the file was never written. After a package install the
  remote view showed a broken image; after an ordinary reboot it showed the last
  frame of the previous boot that had a panel, unchanging, as if it were the
  current screen. Frames from the original-Centaur display gateway went to a
  refresh queue that nothing drained on such a board. The board now renders
  every screen and gateway frame without a panel and sends each one to the
  mirror, oriented as a panel's frame is, so the remote view is the board's
  screen and the keys under it show their effect. Display bring-up also deletes
  the previous boot's `epaper.jpg`, so a frame from an earlier boot is never
  shown as current. Until the first frame of a boot exists, the board-control
  panel shows "Waiting for the board's screen" in its place rather than the
  browser's broken-image icon, and loads the screen when that frame arrives.

- **A remote view that stopped updating left nothing in the board's log**:
  every failure writing `epaper.jpg` for the board-control panel's screen was a
  debug line, and the error line `write_epaper_jpg` logged for a folder it
  could not create also reported a failure the caller already handled. A write
  the filesystem refuses is now a warning the first time it happens, a debug
  line for each frame while it keeps failing, and an info line when a write
  succeeds again; the web is told about a new frame only when one was written.
  A defect writing the frame is logged with its traceback by the display
  scheduler, which goes on drawing the panel.

- **A defect drawing the chess board showed an empty or partial board**: a
  position that failed to parse drew the empty background, a square that failed
  to draw was left out, and each logged one error line with no traceback, so
  the panel showed a wrong board while the game went on. The red check and
  queen-threat highlight dropped silently for the same position. Every position
  the board draws comes from python-chess and the piece sheet is loaded before
  it is used, so these failures can only be defects; they now raise, and a
  redraw requested by a move is logged with its traceback by the game state's
  observer dispatch.

- **A BUSY-timeout on the System card guessed a cause**: the UC8151D wait
  reported "panel unresponsive or incompatible (e.g. inverted BUSY
  polarity)" and the SSD1680 wait named "not an SSD1680/IL3820-family
  panel". Neither is observed -- those are hypotheses for why the pin
  stayed busy. The messages now state only that BUSY was not released
  within the wait.

- **A panel that never signaled during init was logged as an error by the
  driver as well as by the display manager**: an empty connector, a loose
  ribbon or glass the driver does not speak is a hardware condition, and the
  display manager already reports it as "Failed to initialize display" before
  disabling the display. Each of the four panel drivers also logged its own
  "init aborted" line as an error; that line is now a warning. The drivers
  shared four copies of this handling, which now live on their common base.

- **Orange Pi e-paper failed with "No module named 'gpiod'" after a
  successful install**: the GPIO dependency was declared as
  `python3-rpi.gpio | python3-libgpiod`, and apt takes the first alternative
  when neither is installed. On Armbian, where neither is present, that
  installed rpi.gpio and never libgpiod -- the one package the Orange Pi
  e-paper backend imports. The clause had been written believing Armbian could
  not install rpi.gpio at all, but Debian trixie carries it for arm64, so the
  alternative resolved the wrong way on exactly the board it existed for.
  libgpiod is now listed first, which installs it on Armbian and still leaves a
  Raspberry Pi on the rpi.gpio its base image already has, since an installed
  alternative satisfies the clause on its own.

- **Orange Pi Zero 2W board service crash-looped on `import RPi.GPIO`**:
  `epd2in9d.py` still imported `RPi.GPIO` at module load even though every
  pin and SPI call goes through epdconfig. Raspberry Pi OS ships that
  package; Armbian does not. The leftover import is gone, so the libgpiod
  backend can load.

- **Orange Pi Zero 2W e-paper missed the live spi-gpio master**: userspace
  looked for a sysfs driver named `spi-gpio` (the DT compatible). This
  kernel registers the platform driver as `spi_gpio`, so `module_init`
  raised "overlay not loaded" while `/dev/spidev0.0` was already the
  overlay child. Both names are accepted. `module_init` also releases a
  prior libgpiod request before claiming again, because display boot and
  `board.init_display()` both call it on the same singleton; the second
  `request_lines` was EBUSY (lines 76/233/267 already `universalchess-epaper`)
  and crash-looped the service.

- **Orange Pi Zero 2W opened the chess UART at 750 kbaud**: the Centaur MCU
  is 1 Mbps. H618 APB2 boots from OSC24M, so 8250's integer divisor for
  1 Mbps is 2 (24 MHz / 16 / 2 = 750 kHz). Discovery transmitted (`tx`
  climbing) and never heard the board (`rx` stayed 0). The spi-gpio
  overlay now also parents APB2 from PLL_PERIPH0 at 300 MHz (divisor 19,
  986842 baud, 1.32% error). The 50 MHz rate in Allwinner's UART note is
  4.17% and sits on the 8N1 budget. Needs a reboot for the overlay.

- **Orange Pi Zero 2W e-paper nodes were root-only**: after the spi-gpio
  overlay loaded, `/dev/gpiochip*` and `/dev/spidev0.0` stayed `root:root`
  mode 600. The service runs as the UID 1000 user, so libgpiod and spidev
  could not open them. The package now creates `gpio`/`spi` groups, ships a
  udev rule that sets those nodes to `0660`, and applies the same ownership
  during configure.

- **Timed games hid the clock when Show Clock was off**: Show Clock is the
  untimed turn-indicator toggle. The same flag also hid the e-paper clock in a
  timed game, so remaining time vanished and the layout still reserved a blank
  band. Timed games now always show the clock. Show Clock still hides the turn
  indicator in untimed games, and its help names the exception.

- **Original Centaur import rejected any SD card that was not cleanly shut
  down**: the image is loop-mounted read-only, and a card pulled from a board
  that lost power rather than being shut down carries uncommitted ext4 journal
  entries. ext4 will not mount such a filesystem at all until it has replayed
  them, and replaying is a write, which a read-only loop device cannot accept --
  so the mount failed with "write access unavailable, cannot proceed" and the
  import stopped at "Failed to mount the uploaded image." The mount now passes
  `noload`, which skips the replay. Files written in the moments before power
  loss can therefore read as stale, which does not affect the long-installed
  engines, fonts and books the import copies; the option only removes a write,
  so the image is still never modified.

- **Original Centaur import refused every one-partition SD image**: an image
  of only the application partition, which older versions of the capture
  script always made and the current one makes for a card with one Linux
  partition, stopped with "The uploaded image is missing the Centaur
  application partition." The importer told a two-partition bundle from a
  bare ext4 with `tarfile.is_tarfile`, and ext4 begins with 1 KiB of zeros,
  which tar reads as the end of an empty archive. A bundle is now recognised
  by the `ustar` magic in its first header, so a one-partition image imports
  as before, with the existing warning that `settings/epaper.info` is
  missing.

- **Original Centaur import failed when only the settings partition was
  unreadable**: in a two-partition image, a data partition that could not be
  decompressed, mounted or copied stopped the whole import, although the
  application partition had already been read in full and the data partition
  only supplies `settings/epaper.info`. The import now installs the
  application, records the failure, and adds an Event Log warning that the
  settings were not imported beside the existing missing `epaper.info`
  warning. A data partition that cannot be unmounted still fails the import,
  because the mount helper's single mountpoint would stay busy and the next
  import could not mount.

- **Original Centaur import blamed the board for an image with a damaged
  filesystem**: a capture whose `fonts` directory failed its ext4 metadata
  checksum stopped at the stage copy with `cp: ... Bad message`, and the
  import said only "Failed to stage the uploaded image." A stage or mount
  failure whose output carries ext4's corruption errors ("Bad message" or
  "Structure needs cleaning") now says the uploaded image has a damaged
  filesystem and asks for a new capture, if possible with a different card
  reader, since a second identical failure means the card itself is
  damaged. The mount helper runs that copy with `LC_ALL=C`, because sudo
  keeps the caller's locale and a translated error would not be recognised.

- **A failed Original Centaur import left almost nothing to diagnose it with**:
  the privileged mount, stage, unmount and armhf helpers all ran with their
  output captured and then discarded once the exit code was read, so a missing
  sudoers grant, an SD app directory the service user could not read, a busy
  mountpoint and a stale apt index all arrived as one fixed sentence. Anything
  that was not a helper -- a browser upload cut short, a card with no room for
  the 2 GB decompression -- was caught by the worker's catch-all, stored as the
  words "Import failed", and written in full only to ~/debug.log, which is
  truncated on every boot and so was usually gone before the failure was
  reported. Settings -> System -> Event Log now carries the whole run under a
  Centaur import heading: the upload it accepted and its size, every stage as it
  starts, and for each failure the command, its exit code (or that it timed out,
  or could not be started at all) and the tail of what it printed, collapsed to
  one line and bounded so an apt run cannot evict the rest of the board's
  history. Failures that reach the user keep their author-written, path-free
  message, because that one is returned over HTTP; the detail belongs in the
  auth-gated log. Rejected uploads, a save that runs out of disk, an import a
  restart killed and the percent it had reached are recorded too, and a
  successful import files the file count and how long it took, so a slow one has
  a baseline to be compared against. Three steps that used to fail as the
  generic "Import failed" -- the decompression, the copy into the install
  directory, and the engine-proxy hook -- now name their own step and next
  action.

- **Original Centaur in translate mode crashed on a battery poll**: the T5D
  driver calls ``image.tobytes()`` in ``update()`` without checking that the
  framebuffer exists. Translate mode's GPIO shim makes the first paint slower
  than native serial, so a battery event from the board could reach
  ``event_battery_`` before that paint and dump a Python traceback onto the
  panel -- not every launch, only when the race lost. The serial tap now holds
  board-to-Centaur bytes until the display gateway has rendered one frame (or
  ten seconds, so a silent gateway cannot deadlock the link). Direct mode is
  unchanged.

- **The Original Centaur serial tap logged its failures without their
  cause**: a failing LED decoder, a raising piece or exit callback, and a
  restore step the root helper refused were each one error line with no
  traceback, and a failure closing the serial handle left no record.
  - Each is logged with its traceback now. A handle that is already closed
    is a debug line, and the node move-back still runs after any close
    failure.
  - A failing LED decoder was fed every later command and logged once per
    command, at Centaur's poll rate. It is logged once, and LED observation
    stops for the session; forwarding is unaffected.
  - A restore step failing for any reason other than a refused or missing
    helper raises.

- **Original Centaur crashed with any engine other than Stockfish**: Centaur
  always sends Stockfish ``setoption`` lines (Hash, MultiPV, Skill Level) and
  was written against Stockfish's stdout. Other engines print a banner or reject
  unknown options and the session died. The UCI proxy now forwards only lines
  that are UCI, and drops ``setoption`` names the engine did not advertise in
  its ``uci`` handshake. Stockfish still receives Hash (memory-capped) as
  before.

- **Original Centaur never moved when the engine was not Stockfish**: dropping
  banners stopped the crash, but Centaur's bundled python-chess 0.x still saw
  the real engine's option list (CT800 advertises combo/string/button names)
  and ``magic_choose`` still needed a MultiPV ``info`` line before it would
  play. The proxy now presents a Stockfish-shaped Hash/MultiPV/Skill Level
  handshake, inserts ``multipv 1`` on PV info that omitted it, and synthesizes
  a dummy scored PV in front of a bare ``bestmove`` (Drawfish/Worstfish print
  only that). Centaur's Skill Level setoption is still dropped on the way to
  engines that do not advertise it.

- **The Original Centaur engine proxy could write log lines into Centaur's
  engine stream**: the proxy is the engine Centaur launches, so its stdout
  carries UCI to Centaur. Importing the application points the root logger at
  stdout and at a rotating `~/debug.log`, and the proxy never changed that, so
  any log record in that process -- a corrupt-config warning from the settings
  reader, a database migration warning -- was written into the stream Centaur
  parses, and the proxy held the rotating log file open too. The proxy now
  routes its process's logging to stderr only, with no log file, before
  anything else runs, as the derived engines already do. Its own messages go
  through the same logger, so each of its stderr lines now carries a
  timestamp and level.

- **One failed database write stopped recording Original Centaur games for the
  rest of the session**: the proxy's recorder committed each move and never
  rolled back, so after one write the database refused (locked, full,
  read-only), the session refused every later statement. Nothing more was
  recorded for the rest of the proxy's run, the log had an error line on every
  move, and because recording and the web update shared one guard, the web
  board stopped following the game too. A refused write now rolls back and
  drops the rest of that game with one warning, since its later moves would be
  stored with a gap, and recording resumes at the next game. The web update
  runs whether or not the write succeeded.

- **A defect in the Original Centaur engine proxy's side channels read like an
  expected failure, or hung the game**: recording, following Centaur's
  positions, mirroring to the web, and setting up the recorder and the web
  publisher each caught every exception and logged one line without a
  traceback, and closing the engine's input discarded every exception.
  Following the engine's game-ending move was not guarded at all, so a defect
  there ended the thread that forwards engine output and Centaur received
  nothing more. A position with an illegal move, a database SQLAlchemy cannot
  use, and a `fen.log` that cannot be written are still one warning, and an
  engine that has already exited at shutdown is still ignored. Anything else
  is an error with its traceback; play continues, except at shutdown, where it
  raises.

- **Sliding a knight along its L was rejected at the legal destination**:
  reed-switch boards emit PLACE on every empty square a piece rests on. A
  knight moved forward two then one to the side therefore PLACes on the
  orthogonal intermediates of the L, which are never legal knight
  destinations. That PLACE was formed as an illegal move, correction mode
  compared occupancy only to the pre-move position, and the legal final
  layout (knight on the L square) was held as a mismatch. Occupancy that
  uniquely matches a legal resulting position is now accepted as that
  move, including from correction mode, whether the PLACE named the
  destination or a path square. The same recovery covers slider detours
  off the attack ray. Sixteen knight L-path geometries (eight directions,
  two orthogonal orders) are covered. A piece that settles on a legal
  intermediate along a slider's ray is still the short move. Parking on
  a square that is not a legal layout still enters correction.

- **A PLACE with no lift put the board into correction mode**: the Centaur
  sometimes reports a PLACE with no preceding LIFT -- a reed bounce after the
  piece is already seated, a trailing duplicate after occupancy already accepted
  the move, or a ghost PLACE on an occupied square. That was formed into a
  destination-only move. Lichess rejects those unless the square is the pending
  destination, which a bounce on the source or after the turn has switched never
  is, so the board entered correction and the next real lift looked ignored. A
  PLACE that does not change occupancy, with no move in progress, is now dropped
  before it reaches the player. A real missed-lift move still vacates a source
  square, so occupancy no longer matches and destination-only recovery still
  runs; putting a lifted piece back still reaches the player so the lift buffer
  is cleared.

- **A chess app connected over classic Bluetooth behaved differently from the
  same app over BLE**: what the board does when a phone app connects was written
  twice -- once for BLE, once as a copy for RFCOMM nested inside startup -- and the
  two had drifted in four places, each of which only ever broke on one transport.
  Over RFCOMM the menu position was not snapshotted before the game started, so
  suspending that game reopened the top of the main menu instead of the submenu the
  user had been in; the board was never handed over when the app arrived while a
  game was still being built, so it went on playing locally and ignoring the app;
  and the controller was never told when the app disconnected, so it kept routing
  moves to a link that was gone and pieces moved on the board did nothing. Over
  BLE the link was never recorded in the live Bluetooth status, so a connected BLE
  app read as "not connected" on the board and the web, with no emulator or
  connected-since time, and the advertising indicator could not report that
  advertising had paused because a client was connected. Both transports now share
  one pair of handlers, and every routing test runs against both, so a difference
  between them fails instead of waiting to be noticed.

- **A chess app connecting during a game asked to abandon it without saying
  why**: the confirmation showed only "New Game (abandon)" and "Cancel"; the
  name of the connecting app was passed to the dialog and dropped. A header now
  names the app ("Millennium connected", or "Bluetooth app connected" for an app
  that names no emulated board), and the focus still starts on Cancel.

- **A chess app that connected during a game on a board without a display was
  ignored**: the connect handler leaves a running game to the confirmation
  dialog, which is drawn on the game display. With no display the dialog was
  skipped and nothing took its place, so the board was never put in remote
  mode and the app session never started: the app stayed connected to a board
  that ignored it. With no display to ask on, the board now takes Cancel's
  outcome: the game is kept and the app gets the board.

- **The question asked when a chess app connects during a game was never
  drawn**: the application built the menu and routed every key to it, but
  never added it to the e-paper panel, which draws only the widgets added to
  it. The board stayed on screen while the keys answered a question the player
  could not see, and the clock went on charging the player on move. The
  question now opens on the game display like the resign and move-list menus:
  it replaces the board, the clock is paused until it is answered, and Cancel
  brings the board back and restarts the clock.

- **A classic Bluetooth app that disconnected left the board in remote mode**:
  the RFCOMM server's reader cleared its connected flag when the client closed
  the link or the link failed, and then read that same flag to decide whether
  to report the disconnection, so it never reported it. The shared disconnect
  handler never ran: the board went on routing moves to the gone app, pieces
  moved on the board did nothing, and the Bluetooth status still showed the app
  connected. The reader now reports the end of every session while the server
  runs; stopping the server at shutdown still does not.

- **Turning off classic Bluetooth said nothing about it**: starting the board with
  `--no-rfcomm` skipped the RFCOMM server through a branch with no log at all, so
  its absence was indistinguishable from a server that had failed to start. BLE
  reported both of its reasons; RFCOMM reported only the missing-controller one.
  The decision of what to bring up is now made in one place from the hardware and
  the flags together, always with the reason it was skipped, and a test covers
  every combination of the two flags and the controller -- including the invariant
  the branch existed for, that a board with no Bluetooth controller attempts none
  of it and so cannot burn its only core retrying against a missing adapter.

- **A request made from the board's serial, Bluetooth or web thread could be
  silently dropped**: eleven kinds of work are deferred from those threads to the
  main loop, because only the main loop may rebuild widgets or restart players.
  Each was a module-level flag the loop tested and then cleared as two separate
  statements, so a request that arrived between them was erased -- the work never
  ran, and nothing recorded that it had been asked for. From the board it looked
  like a press or a web change that was simply ignored: a settings change made
  while a game rebuilt, a rebuild requested during another one, a BACK on the
  Lichess waiting splash. Testing and clearing is now one locked operation, so a
  request either belongs to that pass of the loop or waits for the next, and a
  test holds the interleaving that used to lose it.

- **The unclean-shutdown warning was drawn on a screen nobody could reach**:
  every boot audits the OS logs for evidence that power was cut before the
  filesystem finished unmounting, and the verdict was displayed by an About
  *widget* that the menu never opened -- the About screen has been menu-driven
  for some time, and the widget survived as the only runtime importer of the
  entry point. The warning now appears where the audit's readers look, as a row
  under About beneath the telemetry, translated in all five languages, and the
  orphaned widget is gone.

- **A defect in the boot-time shutdown audit was logged as a missing tool**:
  each of the audit's four probes (`dmesg`, the journal's boot list, `last -x`,
  and the previous boot's journal) caught every exception, so a defect in the
  audit read as a tool that could not be run, with no traceback. A `dmesg`
  that could not be run was also logged as an error, though an unreadable log
  is not evidence of damage. Only a tool that is missing, refused or times out
  is skipped now, logged as a warning for `dmesg` and at debug for the others,
  and the remaining probes still run. Any other failure is logged with its
  traceback and ends the audit, and the board still boots.

- **A debug log that could not be opened left no trace**: when `~/debug.log`
  (or the web service's `~/debug-web.log`) could not be opened -- a missing
  directory, no permission, a read-only filesystem -- the failure was
  discarded, and the process ran with console logging only and nothing said
  why. It is now a warning on the console naming the file and the error. A
  stdout that refuses line buffering is also a console warning instead of
  being discarded.
  - Console colors were decided from stdout even when the console handler
    writes to stderr, as the engine subprocess's does, and a closed stdout
    made logging setup raise. Colors now follow the stream the console
    handler writes to.

- **A defect recording a Settings event-log entry was a one-line warning**:
  recording an entry caught every exception and logged one warning with the
  entry's category and message. An event-log file that cannot be opened or
  written is already handled where it is opened and by its handler, so a
  failure at that point is a defect at the caller, such as a field that
  cannot be serialized to JSON. It is now an error with its traceback naming
  the category, and the operation being recorded still continues.

- **A failing controller sleep hook, or splash status line, was logged
  without its traceback**: the shutdown hook that sleeps the controller when
  the board service is not running logged a failure as one error line, and so
  did a failure recording its outcome in the event log, so a defect in either
  could not be located from the journal. A failure drawing the board-init
  status ("Board init...", "Board retry 2...") on the splash was logged at
  debug. All three are now logged with their traceback. The hook still
  returns its exit status and records its outcome in the event log, and board
  init still goes on.

- **The WiFi, Bluetooth and Chromecast menus could not open**: three of the
  board's menus reached their status modules through a hand-written
  `__import__("DGTCentaurMods.epaper.wifi_info", ...)`, naming the package as it
  was called before the rename. A string import is invisible to every tool that
  follows imports, so the rename left them behind and nothing reported it: the
  menus raised `ModuleNotFoundError` the moment they were opened. They import
  their modules directly now, and the WiFi and Bluetooth status rows have tests,
  which is what would have caught this. No string imports remain in the
  application module.

- **Chromecast streaming found the board's address with a tool the package
  does not install**: the stream URL's host came from parsing `ifconfig wlan0`,
  and `ifconfig` belongs to `net-tools`, which is not a dependency. Any error
  output also made the command runner return `-1`, which the caller then tried
  to `.decode`, so a missing tool or interface surfaced as an exception rather
  than as "No network". The address now comes from `psutil.net_if_addrs()`, the
  IPv4 address on wlan0 or "No network" when there is none. The unused WPS
  helpers, which built `wpa_cli` command lines by concatenating a caller's
  string, and an unused duplicate command runner in `board/centaur.py` are
  gone.

- **A Chromecast stream logged a refused device and a defect the same way**:
  each device's connection thread logged every failure as one error line with
  no traceback. A device that refuses, drops, or does not answer the
  connection is now a warning, and any other failure is logged with its
  traceback; either way the device shows the error and the stream retries.
  - A failing media status check was a debug line repeated on every 2-second
    poll, so a defect in it left the receiver unwatched with nothing in the
    log. Only a status request the device did not answer is still retried
    quietly; a defect is logged with its traceback and the stream reconnects.
  - Stopping the media, disconnecting, and stopping discovery logged every
    failure at debug. A device that is already gone still is; a defect is
    logged with its traceback, and the remaining devices are still stopped.
    Disconnecting now waits at most 3 seconds for the device's socket thread
    instead of without limit, so a wedged connection cannot hold up stopping
    a stream.
  - A missing pychromecast was one error line naming the module; it is
    logged with the import traceback, so a missing dependency of pychromecast
    itself is distinguishable from pychromecast missing.
  - The Chromecast menu's device search had the same faults: a network that
    refused the search and a defect were the same error line, and a missing
    pychromecast had no traceback. A refused search is now a warning, and a
    missing pychromecast is logged with its traceback; each still shows its
    splash and returns to the menu. Any other failure, in the search or in
    starting the chosen stream, is reported by the boundary around every menu
    action, and stopping the search's zeroconf browser is logged as a
    stream's is.
  - The web app's device search, on the Connectivity page and behind the
    navbar Cast button, answered every failure with an empty list, so a
    search that never ran read as "No Chromecast devices found." Only a
    network that refuses the search still answers an empty list, as a
    warning; any other failure is logged with its traceback and the page
    shows "Discovery failed." Both pages also showed an empty network for any
    error reply from the board, and now show "Discovery failed."

- **A 32-bit OS on a 64-bit kernel was treated as a 64-bit board**: the
  architecture the engine list, the installer and custom-engine uploads check
  against was read from the kernel's machine name alone. Raspberry Pi OS
  32-bit boots a 64-bit kernel by default on a Pi 4, which reports `aarch64`
  while every library is 32-bit, so such a board was offered Berserk, Weiss
  and Arasan, which only build for 64-bit ARM, and accepted 64-bit custom
  engine binaries it cannot run. The architecture now also takes the width
  of the running userland, so that board is `armhf`. The installer also
  takes a prebuilt engine only on an ARMv7 or ARMv8 CPU: the armhf prebuilts
  are built for ARMv7, which a Pi Zero W or Pi 1 (ARMv6) cannot execute
  although it reports the same architecture, so those boards build from
  source.

- **Engines were named inconsistently, and sometimes not by their name**: the
  Settings > Players row derived an engine's label by capitalising its id, and
  the per-player row showed the id raw, so the same engine read as `Ct800` on
  one screen and `ct800` on the next -- neither of which is its name, which is
  `CT800`. An engine added by the operator had no name on either screen. Both
  rows now ask for the engine's display name, from the catalog or from the
  custom-engine registry, and share one summary function so they cannot drift
  apart again.

: the help read "The AI coach's remarks use the separate Coach Language
  setting", sending the user to look for a screen that is not in the menu -- and
  stating the opposite of how the board works. The coach follows this very
  setting: both the board and the web API derive the coach's language from the
  device locale, and the catalog has only one language node. The help now says
  so, in English and in all three translations, which had faithfully carried the
  false statement into Spanish, French and German. A test now holds the
  behaviour the corrected help promises, so the claim cannot drift from the code
  again.

- **Translated help quoted words the screen never shows**: Alerts > Queen Threat
  explains the warning by quoting what the panel draws, and the panel drew
  English when the Spanish and French overlays were written. Localizing the
  alert changed the panel to TU DAMA, VOTRE DAME and IHRE DAME while all three
  help texts still said YOUR QUEEN, pointing at wording that no longer appears
  anywhere. The help now quotes the alert in the language it is drawn in. A
  coverage audit cannot see this class of drift -- both strings are translated,
  just no longer to each other -- so a test now checks each locale's help
  against the alert it quotes, and the Play tile's help against the label the
  tile carries once a game is under way.

- **German tagline differed between the board and the web app**: the splash and
  the web header show the same line, but the German bundles rendered the proverb
  two ways ("Dem geschenkten Gaul ins Maul geschaut" against "Dem geschenkten
  Pferd ins Maul schauen"). Both now read the Gaul wording the proverb uses, as
  Spanish and French already matched across the two bundles.

- **Web app Reload did nothing when a new version was waiting**: The "A new
  version of the app is available" banner posted ``SKIP_WAITING`` to the
  service worker and then waited for ``controllerchange`` before calling
  ``location.reload()``. iOS Safari (and some kiosk Chromium builds) never
  fire that event, or ignore reload outside a user gesture, so the button
  appeared inert and a second tap was discarded by an in-flight flag. Reload
  now navigates in the same tap. Auto-apply still waits for the new worker,
  with a short fallback, and surfaces the banner if that reload is blocked.

- **Move list appears with analysis off**: UP/DOWN during a game highlighted
  a played move in a list that lived inside the analysis widget, so turning
  Show Analysis or Live Analysis off hid or never created it and the arrows
  did nothing. The move list is now its own widget, always built for a game,
  and UP/DOWN always pages it. Wrapping home restores the board; the eval
  panel only comes back when Show Analysis is on.

- **Lichess clock sat ahead of the browser**: Remaining from the Board API
  is a snapshot at that instant, and Lichess starts White's clock when the
  game starts. The board applied that snapshot then left the countdown
  stopped until the first turn, and painting the deferred game widgets
  reseeding the spec's initial time over it. The e-paper froze at 30:00
  (or jumped back to it) while the browser counted down. Remaining now
  starts the timed clock, and widget paint keeps the snapshot.

- **Lichess games used the Game-menu clock**: Start configured the e-paper
  from the local 30 min / 1 min / … control even when a Lichess player was in
  a slot, and remaining updates were applied only when ``wtime``/``btime``
  were millisecond ints, so berserk's ``timedelta`` on later ``gameState``
  events never snapped the widget. Correspondence unlimited
  (``2147483647`` ms) then ran that local clock to flag. ``gameFull.clock``
  now installs the Lichess Fischer pair (or untimed correspondence) before
  the widgets are built, and remaining is applied from both encodings.

- **Joining a Lichess game in progress left the pieces at the opening**:
  The first Board API snapshot for an ongoing game carries every move already
  played. The board treated that as one new remote ply to copy from the
  start position, so the logical game stayed in the opening, the last move
  was either ignored (if it was ours) or lit as a forced move that is not
  legal from there, and correction never asked for a setup. Correspondence
  rejoin after our own last move is the one-ply form of the same hole: that
  UCI was classified as an echo and dropped, so the e-paper stayed at the
  opening and later opponent plies were applied from there. The first
  snapshot now replays the whole list onto the live game and enters
  correction, the same guidance resume uses for a saved position. A single
  new opponent ply during a live game is still one forced move.

- **A Lichess move made off the board left the opponent's reply
  unplayable**: A ply in the local player's colour was treated as the echo
  of a move the board had sent, whether or not the board had sent it. A
  correspondence move made from lichess.org or the app by the same account
  was therefore dropped, the board stayed a ply behind Lichess, and the
  opponent's reply was lit while it was still the local player's turn:
  lifting the piece entered correction instead of indicating the move.
  Playing the missing move on the board to catch up then posted it to
  Lichess a second time behind a correspondence confirmation. The board now
  remembers the ply it posted, and only that ply's echo is ignored. Any
  other ply in the local player's colour is replayed onto the live game and
  correction guides the pieces to it, so the opponent's reply is lit from
  the right position.

- **BACK on Waiting for game left the Lichess seek listed**: The splash
  called stop, but ``board.seek`` is a streamed POST that Lichess treats as
  the live seek until the connection closes. stop() only set a flag and
  joined that thread, so the socket stayed open and the lobby still showed
  the seek. Two later attempts to close it did nothing either: closing the
  ``requests`` session only clears connections sitting idle in the pool, never
  the seek connection that is checked out and blocked in a read, and the
  client the close was asked of exposes no session at all -- berserk keeps it
  on a private requestor, so the call resolved to nothing. Closing the
  response object instead deadlocks against the blocked read. stop() now shuts
  down the sockets of the streams it opened, which both wakes the reading
  threads and sends FIN so Lichess drops the seek; the session is kept
  alongside the client so teardown can find it. BACK is also wired before
  players start, so the key is not swallowed while the splash is already on
  screen and start() is still authenticating. BACK that arrives before
  GameManager exists is recorded so the seek is never posted.

- **A remote Lichess abort left the board in a live game**: When the opponent
  aborted, the Board API streamed status ``aborted``. The player treated that
  as no PGN result and skipped the game-over callback, so the clocks kept
  running and the Lobby / Seek New Game / Cancel menu never appeared. Abort
  (and noStart) now end the game with result ``*`` and offer that menu, the
  same one a board-reset during a Lichess game already uses.

- **The next-game menu after a Lichess abort asked to seek**: That shared menu
  always used the board-reset header "Seek a new game?", so an abort looked
  like a prompt to start another game and never said why the current one
  stopped. Abort now heads the menu with Game aborted, noStart with Never
  started. Setting the pieces back to the start still asks to seek, because
  that gesture is the user's.

- **A remote Lichess resign left the next-game menu closed**: Abort already
  opened Lobby / Seek / Cancel with the reason on the top row. Resign (and
  mate, timeout, draw) only painted the game-over overlay, so after the
  opponent resigned the board sat on that overlay with no way to seek or open
  the lobby. Those endings now offer the same menu, headed Opponent resigned /
  Checkmate / Out of time / Game drawn.

- **A random Lichess seek said nothing about colour**: The seek passed
  ``color=None`` for a random game, and ``requests`` drops None form fields, so
  the request reached Lichess with no colour at all and depended on the server
  defaulting an absent parameter. ``random`` is a colour Lichess accepts in its
  own right, and is now what the board sends, so the seek states what was
  chosen rather than relying on an omission meaning the same thing.

- **A correspondence seek that Lichess rejected kept the board finding an
  opponent**: the correspondence seek is posted on the HTTP session directly,
  not through berserk, so nothing turned an error status into an exception.
  A rejected seek left "Finding opponent..." on the board with nothing listed
  on Lichess. The status is now checked, and a rejected seek shows the seek
  failure as any other failed seek does.

- **Game widgets could paint over the menu after leaving a Lichess game**:
  The started splash hands over to the board five seconds after a game
  connects, on a timer nothing cancelled. A game that ended inside those five
  seconds -- an opponent aborting, or BACK into the back menu -- had already
  returned to the menu when the timer fired, and the board and info overlay
  were drawn over it. Game teardown now cancels that timer, and a timer that
  had already started firing no longer paints.

- **Lichess lobby views held their connections open until collected**: The
  Lichess Settings menu, the Ongoing and Challenges web endpoints, and Add
  Account token verification each authenticate their own HTTP session and left
  it for the garbage collector, so every menu visit, poll and token check
  stacked another idle socket to lichess.org on a board that runs for weeks.
  Each of those now closes the connection when the view it serves is done,
  including an account switch closing the connection it replaces and a failed
  sign-in closing the one it opened.

- **Lichess lobby accept left the board on the waiting splash**: After an
  opponent took the board's seek, Lichess already had a live game -- the web
  player sat on a board waiting for the first move -- but the e-paper never
  left "Waiting for game" and Human moves were never sent. ``board.seek``
  holds an HTTP stream open until Lichess closes it; after a match that stream
  often keeps sending keep-alives, and the player only looked up the game once
  seek() returned. The Board API event stream now attaches on ``gameStart``,
  and ongoing games are polled in parallel with the seek.

- **A NEW Lichess seek attached leftover correspondence**: Opening the Board
  API event stream dumps ``gameStart`` for every game the account is already
  playing, and the match poller attached the first ``nowPlaying`` row. A
  5+0 seek on dgt-32 therefore started correspondence ``arD6VE0v`` (six plies,
  already on the account) before the seek POST had even returned. Ids that were
  already nowPlaying when the seek started are ignored; only a newly
  matched game is attached. Joining a chosen ongoing game still uses that
  id.

- **Lichess takeback left the board on the undone position**: Accepting
  a takeback updated Lichess, but the stream only treated a new ``moves``
  string as another last ply to replicate. The logical game, clocks, and
  correction LEDs stayed on the pre-takeback position. A shorter (or
  diverged) move list now pops to the remaining ply count and guides the
  pieces.

- **Lichess takeback Accept could not be chosen**: Opponent takeback (and
  draw) offers paint Accept/Decline through ``MenuManager.show_menu`` while
  the app is already in a game. Keys in that state went to the game, so TICK
  full-refreshed the panel instead of Accept, BACK opened abort/resign, and
  PLAY suspended. An in-game MenuManager overlay now receives those keys.

- **Setting up a joined or resumed game took back its last move**: After
  every piece placement the board took the last move back when the pieces
  matched the position before it, including while it was guiding the pieces
  into a game that had just loaded. Setting up 1.e4 e5 2.Nf3 one move at a
  time passes through the position after 1.e4 e5, so the second to last
  placement popped 2.Nf3 and the last one (g1 to f3) was then played as a
  new move. In a Lichess game the board was left a ply behind the server,
  and putting the opponent's last piece back mid-game undid that move the
  same way, although Lichess does not accept a takeback from an external
  board. Setup guidance after a resume, a Lichess catch-up, or a Positions
  load now reads no placement as a takeback until the pieces first match
  the game, and a physical takeback is taken only when both players
  support one, so in a Lichess game putting a piece back asks for it to be
  replaced. Taking a move back in a local game is unchanged.

- **The next move after a physical takeback was guided as a misplaced
  piece**: Taking a move back by hand starts by lifting the piece that just
  moved. The side to move cannot move it, so that lift entered correction.
  Putting the piece back popped the move, and the takeback then entered
  correction if the pieces disagreed with the game, but it never ended a
  correction they satisfied. Correction stayed on, so the next lift by the
  side to move flashed its own square as a piece to put back, and the lift
  was not handed to the player. Placing the piece still played the move. A
  takeback now ends correction once the pieces match the game. It does not
  ask the side to move for a move, so an engine whose reply was taken back
  still waits while the human takes back their own move.

- **A timed game reopened by a takeback was played on with the clock
  stopped**: Taking back the move that ended a game clears its result, hides
  the game-over panel and shows the clock again, but the clock itself did not
  run. The app stops it when the game ends and starts it only on a game's
  first turn, so after taking back a mate or stalemate neither side's time
  ran for the rest of the game. A takeback that reopens a finished timed game
  now starts the clock again. During a connected app's session the app keeps
  the clock, so it is left to the app.

- **Taking a move back by hand played the wrong-move sound**: A physical
  takeback starts by lifting the piece the last move landed with, which
  belongs to the side not to move. That lift was read as a mistake: it
  played the wrong-move sound and flashed the square. When the side to move
  could capture that piece, the lift passed as the start of a capture, and
  the mistake was read one step later, when the piece reached its origin and
  formed an illegal move. Every takeback (a quiet move, a capture, castling,
  en passant, or one made while the engine's reply was lit) played the sound
  once, although each completed. The lift of the last move's piece now waits
  for the next placement when a takeback is allowed. On the move's origin it
  continues the takeback, and a captured piece or the castling rook is
  guided back without a sound. Put back where it stood it changes nothing,
  and anywhere else it is signalled as a misplaced piece, as before. Lifting
  another piece first is still read as capturing the last-moved piece. In a
  Lichess game, where the board takes no move back, the lift is signalled at
  once.

- **A Lichess seek is posted only from PLAY or New Game**: Starting the board
  with pieces on it, lifting a piece on the menu, connecting a BLE client, and
  resuming after a reboot all entered game mode with a Lichess slot and called
  ``board.seek`` even though the user never chose New Game. Those paths now
  attach an ongoing game if one exists and do not list a new seek. PLAY, lobby
  Seek New Game, and web New Game still seek immediately. Returning the pieces to
  the opening during a Lichess game asks what to do -- Lichess Lobby, Seek New
  Game, or Cancel, with Cancel highlighted. Cancel returns to the menu without
  seeking, and Lichess Lobby opens the lobby, because a board set back to the
  opening is as often the start of resuming an ongoing game or answering a
  challenge as it is of posting another seek.

- **Incoming Lichess challenges during a seek ask before accepting**: A lobby
  seek is the board's terms. Clicking the account in the lobby (rather than
  taking the seek) sends a challenge on the opponent's clock, rated flag,
  color, and variant. Auto-accepting those started a game the Human had not
  agreed to. An incoming challenge now shows Accept/Decline with those terms;
  Decline returns to the wait splash and the seek stays up. Taking the posted
  seek still starts the game with no prompt.

- **A challenge picked in the lobby did not join its game**: Selecting a row in
  Challenges streamed the challenge id as though it were already a game. That
  holds for an incoming challenge, which keeps its id once accepted, but a
  challenge the board sent is not a game until the other player accepts it:
  Lichess answered ``404 No such game``, the stream thread ended, and the board
  was left in a local game whose moves never reached Lichess. An outgoing
  challenge now waits for it to be accepted -- the panel says so instead of
  reading Loading Challenge -- and joins the game the moment it starts. While
  that wait is up only that challenge may be joined, so another game the account
  has running is not pulled onto the board in its place. BACK leaves the
  challenge standing on Lichess; the board did not create it.

- **Lichess match color does not rotate the pieces**: Lichess can name White
  or Black in the seconds after a match, faster than the physical board can
  be turned. Swapping the Players color control built player 1 as Black.
  Pieces stay on their physical sides: White is always player 1, Black player
  2. After the stream names the account's color, Human sits that slot and the
  e-paper rotates when that color is not the one the Players control chose.

- **The e-paper turned around for the wrong games**: The display flipped
  whenever the human was assigned Black, which is only right for a board set up
  to play White. A player who chose Black had already taken Black's side before
  the seek went out, so being assigned Black -- the color asked for -- turned
  the display to face their opponent, and being assigned White left it facing
  away from the pieces they were playing. Flip is now the disagreement between
  the chosen color and the assigned one: the display turns around when, and
  only when, Lichess hands over the other color. Chosen White and assigned
  Black flips, as before; chosen Black and assigned Black does not.

- **In-game Lichess menus stayed upright after the display turned around**:
  Flip remapped the chess squares and clock rows, but abort, takeback, draw,
  and the next-game offer (Lobby / Seek / Cancel) still painted for the
  original seat, so they were upside down from the far end. The panel now
  rotates the whole framebuffer 180 when that flip is on, and restores the
  mounting orientation when the game ends so the main menu is not left
  inverted.

- **A Lichess seek asked for no color even when one was chosen**: Every seek was
  posted as random, because the color a match names arrives faster than the
  pieces can be turned around. Rotating the e-paper instead of the pieces
  settled that, so the choice can be honored: a pairing with exactly one slot
  set to Lichess now seeks the side the human did not pick. ``color`` on a seek
  names the side the *seeking account* wants, and that account is the opponent,
  so a human who chose White posts a seek for Black and is paired as White. A
  pairing that names no Lichess slot -- a lobby Seek New Game over two engines,
  say -- has no side anyone chose for it and still seeks random, taking whoever
  answers first.

- **The Lichess lobby's New Game could start a local game instead of seeking**:
  The lobby's New Game row, PLAY pressed inside the lobby, and the web lobby's
  card all stashed a join and left the game to be built from the Players slots.
  With neither slot set to Lichess that built exactly what those slots described
  -- pressing New Game inside the Lichess menu started Player 1 against Drawfish
  and posted no seek at all -- because the seek helper refused a pairing with no
  Lichess slot, so the join was quietly dropped. A start from the lobby now
  derives its own Human vs Lichess pairing for that game alone: the human stays
  in the slot it already occupies, an absent one takes slot 1 (White's physical
  side), and the substituted Lichess slot plays as the account the lobby names.
  The saved Players settings are not written, so the next local game is the one
  that was configured. Those rows read Seek New Game on
  the board and on the web, separating them from the New Game that starts
  whichever players Settings describes. Returning the pieces to the opening
  during such a game asks the same question as any other Lichess game: that prompt
  used to read the saved slots, which a lobby game's pairing does not appear in,
  so a reset would have abandoned the game in progress for a local one without
  asking.

- **The lobby's chosen account did not post the seek**: The account picked in
  the Lichess Lobby was written to whichever Players slot was set to Lichess,
  and read back from that slot at seek time. A lobby Seek New Game with no slot
  set to Lichess therefore had nowhere to store the choice and nowhere to read
  it from, so it authenticated with the first saved credential -- signed in and
  listed in the lobby as one account, seeking as another. The account is now a
  property of the lobby (``game.lichess_account``) rather than of a player, so
  the same credential answers the lobby, the account picker and every seek no
  matter how the slots are configured. The per-player Account row is gone from
  the board's Players menu and from the web Players card, and the picker moved
  to the lobby on both. A configuration that bound an account to a slot adopts
  it as the lobby account on first load -- player 1 first, which is the slot the
  lobby signed in as when both were Lichess, and never from a slot that is no
  longer Lichess. Adoption only happens while the config file names no lobby
  account at all, so an upgrade keeps playing as the account it was bound to
  while a lobby account since set back to Default stays Default.

- **The web lobby never listed challenges or ongoing games**: When the lobby
  account moved to ``game.lichess_account``, the account lookup began reading
  it from the game settings, but the web app still built its own settings
  object holding only the two player slots. Every request to
  ``/api/lichess/challenges`` and ``/api/lichess/ongoing`` raised
  ``AttributeError`` before contacting Lichess and returned HTTP 500, so the
  web card offered Retry while the board's lobby listed the same challenges.
  The lookup now takes the account id as a string, and the web app reads it
  from the game settings without running the board's settings migrations, so
  listing the lobby never writes ``centaur.ini``.

- **A malformed request to the web API was answered as a server error**: 85
  API routes each wrapped their whole body in ``except Exception`` and returned
  HTTP 500. That also caught the errors Flask raises for a bad request, so a
  body that was not JSON sent to ``/api/settings`` got 500 instead of 415
  Unsupported Media Type. The same handlers turned a programming error in a
  route into a 500 response even under the test suite, where Flask otherwise
  raises it into the failing test. Routes no longer catch
  ``Exception``. Flask logs any unexpected error at error level with its
  traceback and the request path, and one application-wide handler answers
  ``/api/`` paths with the same generic JSON 500, so no exception text reaches
  the browser.

- **A defect in the board-to-web messaging was logged like the other side being
  down**: the sockets that carry game state to the web app and commands and
  settings changes back to the board reported every failure the same way. A
  callback that raised, a datagram that was not JSON, and a socket that could
  not be bound were each logged as a one-line ERROR with no traceback. A
  command parameter that JSON cannot encode was returned as "not sent", so the
  route answered 503 "Board not running". Now each case is classified:
  - A subscriber that is not running, whether its socket file is missing or
    left by a process that died, is still reported as "not sent".
  - A malformed datagram is skipped with a warning.
  - A failing callback or socket setup is logged with its traceback, and the
    other callbacks still run.
  - A parameter that cannot be encoded raises.

- **A defect in the board app was handled like the failure it was guarding
  against**: handlers written for an expected failure caught every exception.
  - Resuming a saved game skipped any move whose replay raised. A defect in the
    replay therefore resumed the game at a position its stored moves never
    reach. An illegal or malformed stored move is still skipped with a warning.
    Any other error now fails the resume and is logged with its traceback. At
    startup the board then shows the menu; a resume from the web leaves the
    board where it was.
  - A BLE notification that raised for any reason was logged as "Error sending
    via BLE". Only a D-Bus error, the client dropping mid-send, is now reported
    that way; anything else raises.
  - The coach's candidate-move analysis returned no lines on any error. Only a
    dead or stalled engine, or a position the board rejects, does so now. A
    defect reaches the coach's context step, which logs it with its traceback
    and coaches the move without the extra context.
  - Reading the installed version and making the Centaur binary executable
    now absorb only operating-system errors.

  The places that must survive any error still do, and now log it with its
  traceback instead of one line, some of which were at debug level. These are
  the startup steps (the saved-game lookup, Lichess credential migration, the
  USB gadget mode, the update check, and settings hot reload), the main loop,
  the Bluetooth keyboard scan, the Centaur serial tap, the stuck-key recovery,
  and the coach worker.

- **A defect reading the board's serial line was logged like line noise**: the
  board controller wrapped packet routing, the piece and key handlers, waiter
  delivery, and teardown in handlers that caught every exception and logged one
  line such as "Error: ..." with no traceback.
  - A button code the controller does not know was reported as "Error: 160 is
    not a valid Key". It is now a warning naming the code, and the key is
    dropped.
  - A defect handling one packet is logged with its traceback, and parsing goes
    on with the bytes after it. The piece-listener worker, the listener loop,
    the poll loop, and the request worker likewise log a defect with its
    traceback and keep running.
  - The discovery retry stopped on any error as "retry probe failed". Only a
    port that has gone away stops it that way now; a defect raises.
  - Closing the port absorbs only the errors a dying port raises. A port whose
    close fails is no longer kept referenced as if it were still usable.
  - A checksum mismatch on a board-state packet also logged "No failure
    callback set". The callback it referred to was never connected, and is
    removed; the mismatch itself is still logged, and a request waiting for
    that packet still returns no answer.

- **A serial port that failed stopped every later board request, and made
  shutdown wait about 30 seconds to sleep the board**: when a write to the
  board's port failed, the request worker exited without answering the request
  it was running. That caller waited its timeout plus five seconds, and so did
  every later request, because no worker was left to answer. Shutdown sleeps
  the board with three retries, so it waited about 30 seconds before reporting
  the board as not slept. A closed port was answered with a bare exception,
  where callers expect no answer. Now the request worker keeps running: a
  request on a failed or closed port gets no answer at once and is not retried,
  and the failure is logged once until a request succeeds again. A failed send
  also clears the request's response waiter, so the next request no longer
  logs "waiter still set".

- **A piece moved during the inactivity countdown did not cancel it when the
  game's piece handling failed**: the board's events thread reset the
  power-off deadline and took the countdown down only after the piece callback
  returned, inside a handler that swallowed its error. The board could then
  power off mid-game. A piece event now always counts as activity, and the
  callback's error reaches the controller's piece worker, which logs it with
  its traceback.
  - The countdown splash was taken down from the controller's thread while
    the events thread updated it. The piece listener now only flags the
    activity, as web activity already did, and the events thread handles it.
  - A countdown splash the panel failed to show was retried, and logged at
    error, on every loop: twenty times a second for the last two minutes. It
    is logged once with its traceback, and the board still powers off.
  - A failing key callback, or a defect while reading a key, was logged as one
    line and a traceback on stderr, which the board's log does not keep. It is
    logged with its traceback, and the next key is still delivered.
  - Panel failures in the shutdown countdown were debug lines. They are
    logged with their traceback, and the countdown still completes.
  - A sleep command that raised at shutdown was one error line. It is logged
    with its traceback, and the board is still reported as not slept.
  - The application's own power-down did the same with the sleep command,
    logged a failing power-off beep at debug, and logged a failing LED cascade
    as an error without its traceback. A failed serial port during the beep or
    cascade is now a warning, any other failure is logged with its traceback,
    and the controller is still told to sleep.

- **A defect in the game screen's menus, callbacks, and teardown was logged
  without its cause**: the game display caught every exception around them and
  logged one line, some at debug level.
  - The resign/draw menu, the king-lift resign menu, and the move-list action
    menu printed a failure's traceback on stderr, which the board's log does
    not keep. They log it with its traceback, and the menu is still cancelled
    so the game goes on.
  - A failing resume callback or draw-offer resolver was one warning line. It
    is logged with its traceback; the game still resumes, and a draw is still
    accepted when the resolver fails.
  - A widget, the clock, the analysis service, or the engine release failing
    at the end of a game was a debug or error line. Each is logged with its
    traceback, and the rest of the teardown still runs.
  - The `?` hint search reported any error as "no hint". Only an engine that
    died, refused the search, or timed out reads that way now; a defect
    raises.

- **Releasing a game's components logged every failure at debug level**: when
  a game ends, the Lichess session, the controller manager, the game handler,
  and the display manager are released in turn, and a failure in any of them
  was one debug line with no traceback, level with routine tracing. A serial
  port or connection that is already gone is now a warning, and any other
  failure is logged with its traceback; the remaining components are still
  released either way.

- **The web could be sent an empty PGN in place of the game on the board**:
  the chess game service caught every exception while building the PGN and
  returned an empty one, and caught every exception around the web broadcast
  and the per-move clock read, logging each as one debug line. A defect in any
  of them now raises to the game state's observer dispatch or the analysis
  service's listener loop, which log it with its traceback and go on; the
  move stays on the board.
  - A FEN log the filesystem refused to write was a debug line, so a
    Chromecast showing a stale position left nothing in the board's log. It
    is a warning, and the web is still updated.

- **Two analysis workers could run after a game ended mid-search**: stopping
  the analysis service, which every game's display teardown does, waited 2
  seconds for the worker and then dropped it, and the next game's start
  cleared the stop flag the old and new workers shared. A search still running
  past the wait left both workers taking positions from one queue, so two
  plies could be searched, and their evaluations added to the graph, in the
  order the engine lock was won instead of the order they were played. Each
  worker now has its own stop flag and exits once its search returns, and the
  abandoned search is logged as a warning.
  - A defect handling a search result shared the engine's handler and was a
    warning with no traceback, and a defect in the worker loop was one error
    line. Both are logged with their traceback, and the next position is
    still analysed. An engine that dies or times out is still a warning.
  - A defect queuing a played move for analysis was a warning line. It raises
    to the game state's observer dispatch, which logs it with its traceback;
    a full queue is still a warning.

- **Reverse Hand+Brain played the first legal move of a piece type when a
  defect broke the comparison of its moves**: an engine that ignored the
  piece-type constraint left each of that piece's moves to be analysed on its
  own, and that analysis caught every exception as a failed candidate. A
  defect therefore failed every candidate, and the first legal move was
  offered as if the engine had failed. It now reaches the move thread, which
  logs it with its traceback and asks for another piece selection; a
  candidate the engine fails to analyse is still skipped with a warning.
  - The suggestion and move threads logged an engine that died, rejected the
    position, or timed out as an error, the same as a defect, and printed the
    defect's traceback on stderr, which the board's log does not keep. An
    engine failure is now a warning, a defect is logged with its traceback,
    and both still recover the turn as before.
  - The `?` hint in reverse mode logged an engine failure as an error. It is a
    warning, and the hint still shows nothing; a defect raises to the key
    handler, which logs it with its traceback.

- **An engine opponent accepted a draw offer when a defect broke its
  evaluation**: judging the offer caught every exception as an engine
  failure, and an engine failure accepts the draw, so a defect ended the game
  as a draw. Only an engine that dies, rejects the position, or times out
  accepts that way now; a defect raises.
  - An engine whose strength settings could not be generated, because its
    binary could not be probed or the settings file could not be written,
    played at its built-in full strength with only a debug line saying why.
    It is a warning naming the engine.
  - Computing a move logged an engine failure as an error, the same as a
    defect, followed by "Engine returned no move", and printed a defect's
    traceback on stderr, which the board's log does not keep. An engine
    failure is one warning, a defect is logged with its traceback, and the
    player is ready for the next request in both cases.
  - A failure releasing the engine when the player stopped was one error line.
    It is logged with its traceback, and the player still stops.

- **A three-color panel left its red undrawn after a refresh failed**: the
  e-paper scheduler recorded the red plane of a failed tri-color refresh as
  shown, so the next frame with the same red took the black-and-white path and
  the red appeared only once it changed. A failed refresh now forgets the red
  plane, and the next frame draws it.
  - A refresh the panel failed was logged as one error line with its traceback
    printed on stderr, which the board's log does not keep, and its request
    resolved as though the frame had been shown. It is logged with its
    traceback, and the request resolves as `failed`.
  - A defect handling a batch of refreshes left their requests unresolved, so
    a caller waiting on the frame waited out its full timeout. The requests
    resolve as `failed`.
  - A panel that failed to enter idle sleep was tried again on every 0.1 s
    tick, logging the failure ten times a second. It is tried again after
    another idle period.
  - A partial refresh failing on a GPIO line during shutdown was logged as an
    error, where the full and three-color refreshes logged nothing. Every
    panel call that fails after shutdown was requested is logged at debug with
    its traceback.
  - A shutdown race was also recognised by the words "gpio", "closed" or
    "uninitialized" in the driver's message, so a GPIO line or bus that failed
    while the board was running was hidden at debug, or not logged at all.
    Only a failure after shutdown was requested counts as a race now; any
    other is logged as an error with its traceback.
  - A defect in the web mirror's refresh callback was a debug line. It is
    logged with its traceback.
  - A widget that failed to stop when it was removed, when the screen
    changed, at shutdown, or at the original-Centaur handoff was a debug line,
    so a widget left with its thread running could not be traced. It is logged
    with its traceback, and the remaining widgets are still stopped.
  - The status bar stopped its own clock and icons the same way, but the
    install, update and Chromecast icons each caught a failure to unsubscribe
    themselves as a debug line first, and the status bar logged any other
    child's failure as another. The icons let the failure reach the status
    bar, which logs it with its traceback and still stops the children after
    it.
  - A defect subscribing the install or update icon to its service was a
    one-line warning naming the error but not where it was raised. It is
    logged with its traceback; the icon stays hidden, and the screen is still
    drawn, because the status bar is rebuilt on every screen change.
  - A refresh the status bar's time-of-day clock failed to request was one
    error line from its update thread. It is logged with its traceback, and
    the clock still asks again at the next minute.
  - A panel that failed to sleep at shutdown was one error line, and a panel
    that failed to settle before the handoff was a debug line. Both are logged
    with their traceback, and the handoff still frees the panel's SPI and GPIO
    lines.

- **A defect lighting the squares for a CHECK, YOUR QUEEN or hint alert was
  one error line**: the alert strip caught every exception from its LED flash
  and logged the message alone, so a serial port that failed read the same as
  a defect, and the defect left no traceback. A serial failure is a warning
  and the alert is still drawn; any other failure raises, so a check or queen
  alert's is logged with its traceback by the game state's observer dispatch.

- **The on-screen keyboard passed a key on when the board module would not
  import**: it logged one error line per key press and reported the key as
  unhandled, so the key fell through to the next handler. A key reaches the
  keyboard only from the running board app, which has already imported that
  module, so the failure is a broken install and now raises.

- **A menu help tip that failed to show was logged without its cause**:
  pressing HELP in a menu opens the focused entry's tip, and a failure in
  that dialog was one warning line with no traceback. It is now logged with
  its traceback; the menu is shown again as before.

- **Reset Settings reported success when nothing had been reset**: clearing a
  section of `centaur.ini` reports a write that failed by returning false, and
  the reset ignored the result. A reset that changed nothing on disk was
  logged as done, the settings reloaded with their old values, and the
  on-board menu played its success beep. The reset now checks every section:
  when any write fails it logs a warning and the board plays the error tone,
  and the menu plays the success beep only when the reset reached disk. The
  settings are reloaded either way, so the board shows what the file holds. A
  defect in the reset is no longer swallowed as a failed reset; it is logged
  with its traceback by the menu.

- **A settings save that `centaur.ini` refused was reported as done**: a write
  refused on a full or read-only card returned false, and 17 of the 33 places
  that saved settings ignored it. On the web, the Settings page, the
  debug-serial switch, the display-tuning card, the Centaur mode and engine
  controls, the language, timezone and Chromecast source pickers, account
  deletion and the coach-key Clear button all answered success: the page
  showed the change as saved, the board and the other open tabs were told to
  reload settings that had not changed, a display-tuning change was applied
  live to the panel, a new timezone was applied to the system clock without
  being saved, and a deleted account or cleared coach key stayed on disk with
  its token or key. On the board, a toggle in a menu looked changed until the
  next restart. A refused write now raises an error instead of returning
  false. Every web save answers HTTP 500 with "Could not save the setting.",
  which the page shows as a failed save, and nothing is told to reload or
  applied. The board shows "Setting not saved" and stays in the menu, or
  returns to the main menu from the Lichess lobby or the engine manager. The
  menu position, the session snapshot used to resume after a restart and the
  Hand+Brain root_moves statistics log the refusal and carry on, and listing
  accounts still works when the old single Lichess credential cannot be moved
  into an account; it is moved on the next attempt.

- **With the Coach on, web settings outside the Game and Agents tabs were
  never saved**: the web Settings page skipped its automatic save whenever the
  Coach was enabled without a ready AI agent, and judged that from the list
  of agents, which only the Game and Agents tabs load. On every other tab the
  list was empty, so with the Coach on any change there -- Near side, a
  player's type or think time, a display or sound setting -- showed on the
  page but no request reached the board, so no login was asked for and the
  value was back on the next reload. The check is removed and every change is
  saved as chosen. A Coach stored without a ready agent is read by the board
  as not configured, which shows the setup hint and makes no request.

- **The shared engine defaults reported bad input as a failed save, after
  saving part of it**: `POST /api/engine-defaults` skipped a value that was not
  a whole number, saved the rest of the payload, and answered 500 "Could not
  save the setting.". Every value is now checked before any is saved, and a
  bad one answers 400 "Every value must be a whole number." with nothing
  saved.

- **A failing pairing prompt was logged without its traceback, and a defect
  waiting for a splash was hidden**: when the on-board Pair/Reject prompt
  raised, the pairing was rejected and the failure logged as one error line;
  it is now logged with its traceback, and the pairing is still rejected. The
  Bluetooth and engine install/uninstall splashes waited for the panel with
  their own handlers that caught every exception, logging a defect at debug
  or as one warning line; they now use the shared render wait, which waits
  out a slow panel and raises anything else.

- **Bluetooth not answering closed the Devices list with "Action failed", and
  pairing display defects had no traceback**:
  - Opening Settings > Bluetooth > Devices, or selecting a device in it, read
    the paired devices with nothing to catch BlueZ not answering, so the
    whole Bluetooth menu closed on "Action failed" with a traceback for an
    outside condition. The list now shows one "Not responding" row, and
    selecting a device shows "Not responding" and keeps the list open; each
    is one warning.
  - A pairing from the web caught every failure as one warning line. An
    invalid address or BlueZ not answering still is; any other failure is
    logged with its traceback. The web is told the pairing failed either way.
  - Showing a keyboard's passkey, taking down the Pair/Reject prompt, and
    taking down a help or System Info dialog logged a failure as one error or
    debug line. These cannot fail for an outside reason, so each failure is
    now logged with its traceback; pairing still completes, the prompt still
    frees the next pairing, and the menu under a dialog is still shown.
  - The Pair/Reject prompt's beep caught every exception at debug. The beep
    only queues a board command, so a failure there is a defect and now
    rejects the pairing like any other failure in the prompt.

- **A defect behind the Info screen or a menu's text was logged as an
  unreadable source**: each of Info's three sources (telemetry, hardware
  identity, radios) logged any failure at debug as "unavailable", and the
  menu catalog did the same when reading the radios for its Wi-Fi wording,
  so a defect in one of them left no traceback. An unreadable OS source
  (`OSError`) is still logged at debug and its fields are left out. Any
  other failure is now logged with its traceback, and the other fields still
  show; the menu text keeps its Wi-Fi wording. A failure resolving the UI
  language, which falls back to English, is now logged as an error instead
  of a warning.

- **A Chessnut app was told the board was at the starting position when the
  game's position could not be read**: the Chessnut emulator caught every
  exception around its position readers and returned the starting position, so
  the app received a position the board was not in, and an app LED command was
  checked against it. Such a failure now raises to the Bluetooth connection
  that delivered the command, and nothing is sent.
  - A board whose serial port failed while lighting the app's LEDs was logged
    as an error. It is a warning now; any other failure lighting them raises.
  - A failure handling the game's piece event or move printed its traceback on
    stderr, which the board's log does not keep. It is logged with its
    traceback.

- **A Millennium app got no acknowledgement of an LED command when the board's
  serial port had failed**: the Millennium emulator caught every exception
  around each app command, logged one error line, and printed the traceback on
  stderr, which the board's log does not keep. A failed port while lighting the
  app's LEDs is now a warning and the command is still acknowledged; any other
  failure handling an app command raises to the Bluetooth connection that
  delivered it.
  - A failure reporting a piece event to the app was logged without its
    traceback, and the game's position was then sent as the board's occupancy.
    It is logged with its traceback and nothing is sent; a board that cannot be
    read still reports the game's position, as before.

- **A Millennium LED command too short to carry its LED codes raised an error
  after it was acknowledged**: the emulator read the lit move only when the
  codes were present but checked it unconditionally after the acknowledgement,
  so a packet with a slot time and no codes raised `UnboundLocalError` to the
  Bluetooth connection that delivered it. Such a packet is now logged as a
  warning and changes nothing.

- **A Millennium app reading the board's E²ROM got a reply with no address or
  value**: `R` carries the address to read, and a ChessLink board answers `r`
  followed by that address and its stored value. The emulator dropped the
  address and answered a bare `r`, and it kept none of the app's `W` writes to
  read back. It now remembers the value each `W` acknowledged and answers
  `r` + address + that value, or `00` for an address never written. A read
  without a valid hex address is dropped, as a malformed write already was.

- **A Millennium app's report-mode and report-period writes were acknowledged
  with a different value**: a ChessLink board echoes a `W` with the address and
  value it was sent, but the emulator replaced the value with `02` for address
  `02` (automatic report mode) and `03` for address `03` (report period) before
  echoing it. Both now echo, and read back, the value written. The emulator
  still applies neither setting to the board.

- **HIARCS Chess Explorer never received a move from the board and then
  crashed**: the reply to the identity command `I` is variable-length text
  ended by a newline, with the checksum covering that newline. The emulator
  sent `i0055mm` and its checksum with no newline. HIARCS stores identity bytes
  until it sees a newline, so it treated every later reply, including each
  67-byte position report, as more identity text. It never read a move, and
  after a few reports it wrote past its 300-byte identity buffer and crashed,
  for example on opening its settings. The reply is now `i0055mm`, a newline,
  and the checksum of both, as the Millennium simulator already sent it.

- **The Pegasus emulator hid its defects behind a failed serial port**: it
  caught every exception lighting the app's LEDs and logged it at info, and
  caught every exception parsing the app's bytes, logging an error with the
  traceback on stderr. A failed port while lighting or clearing the LEDs is now
  a warning, as in the Chessnut and Millennium emulators, and any other failure
  raises to the Bluetooth connection that delivered the bytes. The app's
  initial command turned the LEDs off twice; it turns them off once.

- **A failure reading the LED brightness settings was used as the default
  without a word**: reading the LED brightness and the Pegasus brightness
  override caught every exception and returned the default, so a failed read
  looked like the user's choice. A missing or non-numeric value still resolves
  to the default in the settings layer; any other failure now raises.

- **A sound setting that was not saved was reported as saved**: the sound
  settings ignored whether the write reached the disk, so a refused save
  returned success. It now returns failure, and the settings layer logs why.
  Every read and save also caught every exception, which a missing or corrupt
  file never reaches because the settings layer answers it; a defect read as
  "sound on" and now raises. An unused toggle function that reported the new
  value even when its save failed is removed.

- **The Millennium simulator logged ordinary Bluetooth conditions as errors and
  hid its defects**: the developer simulator logged a missing or slow
  `btmgmt`, a setting BlueZ refused, a service it could not advertise and a
  client link that dropped as errors, and logged every response it sent at
  error level too. Those are warnings now, and responses are logged at info.
  A defect serving a client, accepting one or handling a BLE write was one line
  with no traceback; it is logged with its traceback, and a defect in the main
  loop ends the simulator with that error instead of exiting as if stopped. A
  channel that cannot be bound no longer prints a traceback on stderr.
  - The Pegasus simulator did the same with a missing or slow `btmgmt`, a
    setting BlueZ refused and the discoverable-timeout success, which are
    warnings and info now. A defect handling a BLE write is logged with its
    traceback instead of one line and the traceback at info, and a defect in
    the main loop ends the simulator with that error.
  - The Chessnut simulator logged an adapter setting or agent registration
    BlueZ refused as an error reading "Warning:"; it is a warning now. A
    defect handling a BLE write is logged with its traceback instead of one
    line and the traceback on stderr, and a defect configuring Bluetooth or
    in the main loop ends the simulator with that error.

- **An engine whose files could not be removed was reported uninstalled**: the
  uninstall logged the failed removal of the engine's binary or directory,
  cleared its install record and returned success, so the web page said the
  engine was uninstalled while it stayed installed with no recorded version.
  Such an uninstall now fails and keeps the record. An extra file such as a
  network left behind does not fail it, and is logged as a warning instead of
  an error.
  - The board's engine screen ignored the result and always said the engine
    was uninstalled. A failed uninstall now sounds the error beep, says the
    engine could not be uninstalled, and stays on the engine's screen.
  - A defect while installing a prebuilt engine was taken for a missing
    prebuilt: a one-line warning, then a source build that can take an hour.
    It now fails the install and is logged with its traceback.
  - A defect during any install was logged as two error lines with the
    traceback as text, and a file-system error without one. Both are logged
    with their traceback. A defect in an install-progress listener, or in the
    install queue, is logged with its traceback too.
  - A package install that stalled was logged as an error ahead of the check
    that decides whether the packages arrived. It is a warning.

- **`build.sh --with-lc0` stopped at lc0's configure step**: it passed
  `-Dnvcc=false`, an option lc0 v0.32.1 does not declare, so `meson setup`
  stopped with `Unknown options: "nvcc"`. The option had been removed from the
  on-device build only: the on-device build, `build.sh --with-lc0` and the
  engine-build workflow each kept their own copy of the lc0 tag and options.
  All three now take them from `lc0-build-options.sh`, beside
  `build-maia.sh`.

- **No board had the Leela network**: Maia's install fetched the T1-256x10 net
  from the lczero training server's `get_network?sha=` URL, which answers 400,
  so every install and repair logged three failed attempts and finished
  without it. The net is
  now fetched from the lczero storage server (`t1-256x10-distilled-swa-2432500`,
  about 37 MB), and a download whose sha256 is not that of the file tried
  with lc0 v0.32.1 is deleted with a warning instead of being kept.

- **An engine archive with a Maia directory but no lc0 installed Maia anyway**:
  the prebuilt install copied whatever directory the archive held for the
  engine and recorded it installed, so an archive holding Maia's weights
  without `lc0` -- what the engine-build workflow produced when lc0 failed to
  configure -- would have left a Maia that could not start.
  A directory without its engine's binary is now passed over, and the engine
  is built from source as when no prebuilt exists.

- **An engine player that could not load its engine lost the reason**: the
  engine registry's background loader passed the player a new, unclassified
  error in place of the classified load failure, and turned a defect while
  launching into the same "could not load" result, so neither the player nor
  the log showed what went wrong. The player now receives the load failure
  that names why the engine would not start, and a defect is logged with its
  traceback and raised.
  - A defect in the code that takes a freshly loaded engine was one error
    line. It is logged with its traceback, and the engine is still released.
  - A failure quitting an engine for any reason but its process having died
    was a debug line. It is logged with its traceback, and shutdown still
    quits the remaining engines.

- **A release published without notes would have failed every update check**:
  GitHub sends such a release with `"body": null`, which the release parser
  read as a string, and the handler around it reported the error as "Could
  not fetch releases" on every board while that release was among the last 20.
  A release with no notes or no title is now read as one. No current release
  has a null body.
  - A missing or timed-out `curl`, and a release list that is not JSON (as
    from a captive portal) or not a list, were logged as errors. They are
    warnings, and the check still reports that availability is unknown.
  - A defect while reading the release list, while downloading, or in an
    update-event listener was logged as one line with no traceback, the first
    two as if the network had failed. Each is logged with its traceback, and
    the Updates menu no longer logs a failed check a second time.
  - A version part such as `²`, which `isdigit` accepts and `int` rejects,
    made the comparison fail and the release be skipped. It is ignored like
    the version's other non-numeric parts.

- **A classic Bluetooth app's dropped link was logged as an error, and a
  defect handling its data as one line**: the RFCOMM server caught every
  exception around its sockets and callbacks and logged one error line.
  - A link that fails while reading, sending, or closing is a warning: a phone
    out of range is not a fault of the board. `send` still reports the failure
    to its caller, which logs it.
  - A failing connect, data, or disconnect callback is logged with its
    traceback, and the server goes on reading the client.
  - A send that fails with anything but a link failure raises, where it was
    reported as a dropped link.

- **A classic Bluetooth server whose adapter could not be prepared never
  accepted a connection**: when `bluetoothctl` could not power the adapter or
  set its name, the error ended the server's setup thread, so the server read
  as running while its socket was never opened and a phone already paired
  could not connect. The server now logs a warning and opens its socket and
  pairing anyway.
  - A defect in the callback that announces a pairing phone was logged as one
    line; it is logged with its traceback, and the phone is still confirmed.

- **Classic Bluetooth pairing stopped for good, or retried ten times a second,
  when its tools could not run**: a `bluetoothctl` that could not power the
  adapter ended the pairing thread, so no phone could pair until a restart,
  and a `bt-agent` that could not start was relaunched every 0.1 seconds with
  an error logged each time. A pairing attempt whose tools fail now logs one
  warning and is retried after 5 seconds.

- **Relay mode ended its session on a callback defect and leaked a refused
  socket**: in `--relay` mode, a defect forwarding the shadow target's data
  ended the relay session after one line, and a connection the shadow target
  refused left its socket open. Now a callback defect is logged with its
  traceback and later data is still relayed, and a refused socket is closed.
  - A shadow-target link that fails while reading or sending is logged as a
    warning, where it was an error; a defect sending raises, where it was
    reported as a dropped link.
  - A failed connection or scan is logged once, where it also logged a bare
    traceback as a second error.
  - A defect in the disconnect callback is logged with its traceback, where
    it escaped the receiver thread and missed the log.

- **A defect reading the WiFi status read like a missing network tool**: the
  WiFi status caught every exception around `ip` and `hostname` and left the
  field blank with a one-line warning, and the radio switch reported a defect
  as a failed toggle. Only a tool that cannot start, times out, or prints an
  unparseable address reads that way now; a defect raises.
  - A defect in a WiFi status subscriber was a one-line warning, and one in
    the status monitor's loop a one-line error. Both are logged with their
    traceback.
  - The adapter's MAC address is read from sysfs directly, where a `cat`
    process was started for it on every five-second status poll.

- **A defect in a Wi-Fi scan, connect or forget read like a refused tool**:
  every call to `iwgetid`, `iw`, `nmcli` and the Wi-Fi admin helper caught
  every exception, so a defect gave an empty network list, no saved networks,
  "Connection failed" or a network that was not forgotten, with one log line
  and no traceback. Only a tool that is missing, refused or times out reads
  that way now; a defect raises to the menu or the web request, which log it
  with its traceback.
  - A scan or connect that timed out, could not run, or exited with an error
    was logged as an error, although the board and the web page already show
    the user the outcome. Each is a warning, like the other Wi-Fi tool
    failures.

- **A defect drawing a board Wi-Fi screen read like a slow panel**: the
  Scanning, Connecting, failure and password-keyboard screens each waited for
  their frame and logged any exception at debug as "continuing". They use the
  shared render wait now, which continues only when the frame is late; a
  defect raises to the menu, which logs it with its traceback. The password
  keyboard's wait moved inside the step that releases the keyboard, so a
  defect there no longer leaves key presses routed to a keyboard nothing
  reads.

- **A defect handling a BLE app's write, or showing a pairing code, was logged
  as one line**: the BLE manager's Millennium, Pegasus and Chessnut write
  characteristics and its pairing agent caught every exception and logged one
  error line with no traceback, although the emulators raise a handler's
  failure to the transport that delivered it. Each is logged with its
  traceback, and BlueZ still gets its reply.
  - An advertisement BlueZ will not unregister while the manager stops was an
    error; it is a warning, since the adapter may already be going away.

- **A game's failed database write was logged without its cause, and some left
  the session unusable**: the game manager caught every exception around each
  write and logged one line with no traceback.
  - Saving a move, a move's analysis, the live clocks, the result, a takeback,
    and an abandoned game now share one handler. It logs the failure with its
    traceback and rolls the session back. The game goes on in every case, as a
    game with no database does.
  - A failed result save or takeback was not rolled back. When the database
    itself had failed, the session stayed in the failed transaction and the
    game's later writes failed with it. Marking a game abandoned was logged as
    a warning with no rollback.
  - A failed live-clock save was logged at debug. It is now an error, once per
    clock tick while the database keeps failing.
  - A failing move callback, remote-app session callback, web-board piece
    listener, setup display handler, or background game task is logged with
    its traceback. The game continues as before.
  - A failure in the local game's handling of a turn, new game, game end or
    takeback printed its traceback on stderr, which the board's log does not
    keep. It is logged with its traceback. A failure handling a move, which
    the local game also caught, now reaches the move callback's handler above.
  - A defect while setting the clock from a remote snapshot, reading the time
    control, lighting a pending move, or resetting to the start position was
    caught and logged at debug or as one line. It now raises to the caller.
  - Executing a player's move caught any `ValueError` or `AssertionError`
    from applying it as an illegal move. Applying a move also notifies the
    position's observers after the board has taken it, so a defect in one of
    them was logged as an error with no traceback and the board was sent into
    correction mode against a position the game had already left. Legality
    is now checked before the move is applied: an illegal move is a warning
    naming it, followed by correction mode as before, and any failure while
    applying a legal move raises with its traceback.
  - A failure while checking the physical board after a move was logged at
    debug with no traceback. The board read reports every serial failure as
    no reading, so such a failure is a defect, typically in correction mode
    or its guidance. It is now logged with its traceback, and the game-end
    handling that follows, which saves the result, still runs.

- **A database that failed to load at start was logged without its cause,
  and every start warned about SciPy**: the game manager loads the database
  models and SQLAlchemy on a background thread at start, and the models
  create and migrate the games database as they load. A failure there (a
  missing, locked or read-only file) turned saving off for the session with
  one error line and no traceback. It is now logged with its traceback, and
  games still run unsaved. SciPy, which correction guidance uses when
  present, is installed by no package, so every board logged "scipy import
  failed" as a warning at every start; that is now one info line saying the
  fallback is in use. A SciPy that is installed but fails to import for any
  other reason raises with its traceback instead of being reported as
  missing. The database now loads before SciPy, so that failure cannot
  prevent saving.

- **A defect reading the configured database chose the default one**: the
  database location caught every exception around reading
  `[DATABASE] database_uri` and used the default SQLite file, so a board
  configured for another database could save its games to the wrong one with
  no record. The settings reader already recovers from a missing, unreadable
  or corrupt config file, so nothing is caught around it now and a defect
  raises.

- **A database migration that failed at start was discarded with a false
  explanation**: loading the database models creates any missing table and
  then adds the columns older databases lack, and any failure in that second
  step was discarded under a comment saying the table might not exist yet,
  which cannot happen once the tables are created. A database that refuses
  the change -- locked by the other process migrating at the same moment, or
  read-only -- is now a warning naming the error, and the migration is retried
  on the next start; until then the added columns are missing. Any other
  failure is a defect and raises while the models load, which the game
  manager logs with its traceback before running games unsaved.

- **A defect in a Lichess game read like Lichess being unreachable, and could
  end the game**: the Lichess player caught every exception around each
  Lichess call and callback, and logged one line with no traceback.
  - A defect handling one event of the game stream ended the stream and put
    the player in error ("stream disconnected"), leaving the game on Lichess
    without the board. Each event is now handled on its own: a defect is
    logged with its traceback, and the next event is still handled.
  - Only failures of Lichess or the network are handled as such: berserk's
    errors, ``requests`` errors from a stream, and a body that is not JSON.
    Anything else from a Lichess call is a defect. In a call the game makes
    (starting the player, posting a move, resigning), it raises to the caller.
    On the seek, game-stream, event-stream, poll, and challenge-prompt threads,
    it is logged with its traceback.
  - A failed resign, draw, takeback, or abort request was logged at error. It
    is a warning now, and the takeback apology sent after a decline is logged
    the same way instead of being dropped silently.
  - A defect while posting a move was retried twice as a network drop before
    being reported. It now raises at once.
  - A defect while connecting or authenticating was reported as an API client
    error or an invalid token. It now raises to the caller, and the unused
    "API client error" message is removed.
  - The clock callback was retried without the ticking side whenever it raised
    ``TypeError``, so a ``TypeError`` from inside the callback applied one clock
    update twice. It now always receives the ticking side.
  - A defect in lighting the opponent's move was logged as "Invalid move from
    Lichess".
  - The game-connected and game-over callbacks and the game-over sound log a
    failure with its traceback. The game still becomes ready, and still ends.

- **A revoked Lichess token read as Lichess being unreachable, and an outage as
  a token that could not be verified**: every failure signing in to Lichess was
  classified the same way. Only a 401 from Lichess now counts as a rejected
  token.
  - The board's Lichess lobby showed "Could not reach Lichess server" for a
    revoked or expired token, so its Invalid Token screen, with the way into
    Accounts, never appeared. The web lobby lists answered 502 instead of the
    409 they give for a token problem.
  - Adding a Lichess account said "Could not verify token with Lichess" both
    when Lichess rejected the token and when Lichess could not be reached. It
    now says that Lichess rejected the token, or that Lichess could not be
    reached and the token was not checked. A Cloudflare challenge is still
    reported as the server blocking the board, and any other error answer is
    still "Could not verify token with Lichess".
  - A Lichess player whose sign-in failed recorded an invalid token whatever
    the cause; it now records the same distinction.
  - A defect while signing in was reported as one of these failures. It now
    raises, after closing the connection the sign-in opened.

- **The board's No API Token and Invalid Token screens offered no way into
  Accounts**: the lobby asked for an Accounts button on these two errors and
  opened the Accounts menu when it was chosen, but the error splash ignored the
  request, so any key only dismissed it and the player had to find System >
  Accounts alone. The error now sits above a focused Accounts row, and BACK
  dismisses it. After Accounts the lobby signs in again: it opens if the token
  now works, and shows the error again if it does not. A chess app connecting,
  PLAY, or a piece moved while the error is up now unwinds the menus instead
  of being dropped. A missing library and an unreachable Lichess, which
  Accounts cannot fix, stay a dismissible splash.

- **The Lichess lobby's Ongoing and Challenges lists chose their error panel
  from words in the error's text**: a "401" or "403" anywhere in it showed the
  token-permission panel, so a Cloudflare challenge's 403 asked for token
  permissions. The panel now follows the error itself: a scope Lichess names
  as missing, a 401, no answer (the network panel, a Cloudflare challenge
  included), or any other answer, shown shortened.
  - An ``AttributeError`` anywhere in either list, its menu included, said the
    berserk library was too old and should be updated. The fallbacks it
    stood for cover berserk before 0.13, which the pinned 0.14.0 rules out,
    so they and their two messages are removed.
  - Any other defect in either list was shown as the list failing. Both kinds
    of defect now raise.
  - A defect drawing an ongoing game's position before Join was dropped with
    no record. It is logged with its traceback, and Join is still offered
    without the diagram.
  - A list Lichess could not give was logged at error. It is a warning now.

- **Malformed input to the web app was answered as a server error**: three
  kinds of bad input reached code that raised on them:
  - A NUL byte (``%00``) in Basic-auth credentials raised ``ValueError`` from the
    account lookup and PAM, and in a WebDAV path from ``os.path.realpath``. That
    login is now refused with 401, and that path with 403.
  - A ``/getgames/`` page that was not a whole number raised ``ValueError``. It
    is now 404, as ``/getgif/`` already answered.
  - A change-password body that was valid JSON but not an object (an array, a
    string, ``null``) failed on ``data.get``. It is now 400 "Invalid JSON body".

  The change-password route also decodes the signed-in username with the same
  function that authenticates the request. It previously parsed the header
  with rules of its own.

- **WebDAV DELETE and MOVE reported success when nothing happened**: both
  methods ignored every error and answered 2xx, so a file manager showed a
  non-empty folder as deleted, or a file as renamed into a folder that did not
  exist, while the file stayed where it was. A missing source is now 404. A
  refusal from the filesystem, such as a folder that is not empty, a missing
  destination parent, or no permission, is now 409 Conflict, and the reason is
  logged at warning level. A failed PUT, MKCOL, or GET is also logged; these
  were already answered with 500.

- **A WebDAV listing with ``Depth: infinity`` was a server error**: PROPFIND
  read the header with ``int()``, so the ``infinity`` value RFC 4918 defines
  raised ``ValueError`` and answered 500. The share lists one level at a time.
  So it now refuses ``infinity`` with 403 and the RFC's
  ``propfind-finite-depth`` error, as RFC 4918 section 9.1 describes. Any value
  other than ``0``, ``1``, or ``infinity`` is now 400; ``2`` and ``-1`` were
  previously answered as depth 0. A request without the header is still
  answered as depth 0.

- **A web password with spaces at either end could never sign in**: the login
  stripped surrounding whitespace from the password before checking it. The
  change-password form stores the password exactly as typed. So a password
  set through the web with a leading or trailing space was checked without it
  and refused. The password is now checked exactly as sent.

- **The Settings password form promised a 4-character minimum the board
  refuses**: the board requires at least 6 characters. The form checked for 4
  and said so in every language, so a 4- or 5-character password was sent
  anyway, and the board's English-only error came back. The form now checks
  for 6, and every language's message says 6.

- **A database failure looked like missing games**: when the games database
  could not be read, the WebDAV ``/PGNs`` folder listed as empty, and a game's
  PGN and ``/getgif/`` animation answered 404, as though the games had been
  deleted. These requests now raise, so the failure is logged with its
  traceback and answered as a server error.

- **A defect in the Lichess lobby or sprite routes was reported as an outside
  failure**: the lobby's ongoing-games and challenges routes answered any
  exception with 502 "fetch_failed", which the web card shows as Lichess being
  unreachable. The sprite list and preview routes answered any exception with
  the default-only list or 404, as though the sheet file were bad. The lobby
  routes now answer 502 only for berserk's ``BerserkError`` (a network failure
  or an error status) or a response that is not JSON; those are logged at
  warning level, not error. The sprite routes fall back only on ``OSError``, an
  unreadable or undecodable sheet file. Any other exception raises and is
  logged with its traceback.

- **An unreadable display image left no trace, and a font defect drew the
  default font**: the resource loader caught every exception around opening an
  image or a font. An image that could not be read or decoded was returned as
  missing with nothing logged, so a logo or picture absent from the e-paper
  display could not be told apart from a file that was never installed. Font
  loading fell back to the built-in bitmap font for any exception, so a caller
  passing a size Pillow cannot use drew the wrong font in place of failing. Both
  now fall back only for a file that cannot be read or is not a supported
  format (``OSError``), or an image too large to decode safely; each is one
  warning naming the file. Any other exception raises.

- **Rated could not be reached without a Lichess player slot**: Rated has always
  been stored once for the board (``game.lichess_rated``) but was drawn as a row
  on the player card, shown only while that slot was set to Lichess. Seek New
  Game posts a seek from a pairing the saved slots need not describe, so with
  neither slot online the toggle deciding whether that seek put the account's
  rating at stake was on no screen at all, and whatever it was last left at
  stood. Rated is now a lobby row directly under Account, on the board and on
  the web, beside the account whose rating it stakes. The board row reads Rated
  On or Rated Off with a checkbox, and selecting it writes the opposite value
  and redraws, so the state is visible before the seek goes out.

- **A defect resolving the board's language was only a warning**: every board
  string looks up the UI language, and any failure there was a warning before
  English was used. Reading the language has no expected failure -- the
  settings reader recovers from a missing or corrupt file itself -- so a
  failure is now an error with its traceback, and the board still renders in
  English.

- **The rest of the board was English in every language**: localizing the
  Lichess screens left every other screen that does not come from the menu
  catalog still built from English literals, so a Spanish or French board read
  in its own language until it did anything: the countdown a long PLAY hold
  draws and the one an idle board shuts down on, the Shutting down, Rebooting,
  Suspending and Press [▶] screens, the startup steps from Bluetooth through
  Ready, the clock's White/Black and whose turn it is, CHECK and YOUR QUEEN, the
  move list's header and every paged screen's Page x of y and Next, the
  promotion pieces, the resign, draw and abort prompts including the one a
  lifted king raises, the take-back and new-game-from-here actions, End Game,
  the engine manager end to end (tier headings, an engine's status line, the
  install and uninstall screens, the stop, discard and paused-install prompts),
  the update screens, the Chromecast and Bluetooth screens with their pairing
  confirmation, the About readings, the WiFi panel, the coach's key and model
  rows, and the status and error text a Lichess game reports while connecting,
  seeking or waiting for an opponent. All of it now comes from the string
  bundle, translated into Spanish and French; roughly 130 strings in total.

  Two tests keep it that way. One walks the modules that draw the board and
  fails on any literal handed to a row, a widget or a splash, because a literal
  is invisible in English and invisible in review -- which is how all of the
  above survived the first pass; the strings that genuinely need no translation
  are listed with the reason rather than scattered. The other reads six of the
  screens in Spanish and checks the substitutions still land, since a scan can
  see that a string is looked up but not that it is the right one.

  Two of those strings were looked up under keys no bundle held, and a lookup
  with nothing to find returns the key itself, so in every language the board
  showed `update.downloading` while an update downloaded and
  `bluetooth.connecting_device` while it connected a Bluetooth device. Both
  are in all nine bundles, and a third test fails on any key the board code
  looks up that the English bundle does not hold.

- **The Positions menu was English in every language**: opening Positions
  built every category and packaged position row by title-casing the INI
  key (Pawn Endgames, Mate In 1 Back Rank), so a Spanish or Dutch board
  showed an English menu. The chrome around it (End Game?, Cancel) already
  came from the string bundle. Categories and packaged names now come from
  that bundle on the board and the web; a custom overlay entry still
  title-cases because that name is the user's.

- **An unreadable saved-positions file was dropped without a word**: the
  positions loader caught every exception around `positions.ini` and the
  user's `positions.custom.ini` and logged an error only when the caller
  passed a logger, which the board's Positions menu does not. A file that
  exists but cannot be opened was skipped by the INI reader with no record at
  all. A file that cannot be opened, is not UTF-8, or is not valid INI is now
  one warning naming it, logged to the application log when no logger is
  passed, and the other file still loads; a defect raises.

- **The board's Lichess screens were English in every language**: Players and
  its menus translate, but the lobby they open was built from English literals
  rather than from the catalog the web card reads, so choosing Español or
  Français gave a Spanish menu leading to an English lobby: its five rows, the
  help behind Rated, Ongoing Games and Challenges, the seek screen with its
  clock and colour, Connecting and Exiting, the accept prompts a challenge, a
  takeback or a draw offer interrupts a game with, the prompt after setting the
  pieces back to the start, and the errors for a missing scope, an expired
  token or an unreachable server. The rows and their help now come from the
  catalog nodes the web renders, which also ends the board's second copy of the
  Ongoing Games and Challenges text; the rest comes from the board string
  bundle, translated into both languages. Add Account and the delete
  confirmation followed, because the lobby's Account row is how they are
  reached. The Rated help the board had -- which says what a rated game costs
  and that it governs every seek, where the catalog only said Casual when off
  -- is now the one both surfaces show.

- **The Lichess lobby was part English on a Spanish or French board**: Rated
  arrived in the lobby without a Spanish or French entry, and a menu string a
  translation omits falls back to English with nothing raised or logged, so the
  row simply read Rated in both. The row that seeks was still called Nueva
  partida / Nouvelle partie, the name it carried before it was separated from
  the New Game that starts whichever players Settings describes, and its help
  still sent the reader to Players for the rated flag that now sits one row
  above it -- as did the English it was translated from. All three are
  corrected. Every translatable string in the menu catalog is now measured
  against each translation, so one added on the English side and forgotten on
  the other fails there instead of shipping as an English row in a Spanish
  menu; strings that read the same in both languages (Chess960, Bluetooth, each
  language named in itself) are listed as such with the reason, rather than
  going unnoticed among the gaps.

- **Lichess Lobby is the play menu on board and web**: User, Ongoing Games,
  Challenges, and New Game sat behind Players → Lichess Settings → Play. That
  extra Play page is gone. Players → Lichess Lobby opens those rows directly
  (Account first, Ongoing Games and Challenges always listed, then New Game).
  Selecting Ongoing or Challenges shows how that feature works, then the live
  list (or back to the lobby when the account has none). Account selects which
  saved Lichess login the board plays as. Add or delete logins is Accounts at
  the end of that picker. The web Players card uses the same
  catalog children and can start a join on the board.

- **Lichess Play no longer has an API Token row**: Accounts replaced that
  editor. The Play lobby still offered Token and wrote the active credential
  from there, a second place to change the same secret. Token is gone from
  Play; add or edit a login under Players → Lichess Lobby → Account →
  Accounts.

- **Start from position is refused when a slot is Lichess**: A Lichess seek,
  challenge, or ongoing game always starts from the opening. Loading a
  catalog position or Play-from-here with Lichess as a player would put this
  board on a different game than the remote opponent. Positions, the web
  setup-position API, and New-game-from-this-ply now show "Unavailable with
  lichess as a player" and leave the current game untouched.

- **Cancelling shutdown no longer blanks a waiting splash**: Long-press PLAY
  during a Lichess seek (or any other modal) replaced "Waiting for game" with
  the countdown splash, and the panel manager kept only one modal by stopping
  and discarding the first. Releasing PLAY removed the countdown and painted
  an empty stack -- game widgets are deferred so they will not wipe the wait
  splash, so the panel went white and slept while the seek kept running.
  Inactivity countdown used the same add/remove pair. A displaced modal is
  now parked without being stopped and put back when the one that covered it
  is removed. A real screen change still tears parked modals down, so a
  connected game cannot resurrect the wait splash.

- **Releasing PLAY during the shutdown countdown is honoured**: On a slow
  panel the countdown splash's first refresh blocks for up to two seconds,
  longer than the hold. The PLAY key-up was queued during that wait, then a
  drain of every pending key threw it away before the countdown looked for
  it, so the countdown ran to completion (or only cancelled on a second
  press). The drain is gone. PLAY is watched during the splash wait and
  through the countdown; other keys are still discarded so they cannot
  dispatch afterwards.

- **A splash that failed to show left only a debug line**: the full-screen
  splash shown before a shutdown, power-off or restart, and the splash that
  reports an error from a menu, caught every exception and logged its message
  at debug, so a defect left no trace in the board's log, and a panel that
  never confirmed the frame read the same as one. A panel that does not
  confirm the frame in time is a warning; any other failure is logged with
  its traceback. Both splashes still return instead of raising, so the
  shutdown or the menu goes on, and a failure taking the error splash down is
  logged with its traceback too.

- **Localized e-paper headlines no longer run off the 128px panel**: French
  "Les blancs gagnent" is 135px at the game-over winner's 16px font, and
  Spanish "Ganan las blancas" is 129px, so centered drawing started at a
  negative x and lost glyphs on both edges. Turning wrap on in that 18px
  slot dropped the second line, so the user saw "Les blancs". TextWidget
  now has an overflow policy: wrap when the slot is tall enough for the
  wrapped lines, otherwise shrink the font until one line fits. Game-over
  gives the winner two lines when it needs them and merges the move count
  with the clocks if the extra line would push times off the 72px strip.
  Menu button labels, clock names, setup titles, and help headings use the
  same policy.

- **Original Centaur engine settings auto-save**: Engine and strength on
  Settings -> Original Centaur required an explicit Save, unlike every other
  value setting and unlike Direct Mode on the same card. Changing a dropdown
  and leaving the tab discarded the choice. The dropdowns now persist on
  change through the existing engine-proxy endpoint; changing the engine
  resets strength to Default the same way Players does. The Save button is
  gone. The card still says the proxy reads the values the next time Centaur
  launches.

- **Renaming, deleting or resetting an engine profile left the settings that
  used it pointing at nothing**: a profile is a section in the engine's `.uci`
  file, and three settings name one by section name -- both player slots'
  strength and the Original Centaur level. Nothing enforced the reference, and
  the failure was silent in the worst way: with no matching section the engine
  player falls back to the file's engine-wide `[DEFAULT]` at game start, so the
  board played at a strength nobody had chosen, with no error on the panel, in
  the web UI or in the log. "Reset profiles" dangled every reference to a custom
  profile by design, since it discards them. Renaming can no longer strand
  anything, because a profile's name is no longer its identity (see the profile
  identity entry under Added). A delete or a reset repoints only the references
  whose target is genuinely gone -- so a reset that re-derives the same ladder
  moves nothing -- and reports what it moved, making the consequence visible at
  the moment of the action instead of being discovered by playing a game at the
  wrong strength. The Original Centaur level's cached options are re-resolved
  with it, because the proxy launches from that cache rather than from the level.

- **A profile could be given a name that made it unmaintainable**: profile names
  were checked only for the four characters that break the INI file, but the name
  was also the REST path segment the editor addressed the profile through. `a/b`
  is a valid section header and does not match Flask's default string converter,
  so a profile named that way could be written and then never reached -- the
  editor listed it and offered Save and Delete buttons that could only ever fail,
  leaving hand-editing the file as the only way out. A name can no longer reach a
  section header at all, and the header itself is now checked against an allowed
  character set (letters in any language, digits, spaces and the punctuation real
  names use) rather than a list of four forbidden ones, which also refuses the
  INI comment delimiters and the interpolation character.

- **The Auto coach sized itself against the profile's name rather than its
  strength**: choosing Auto reads the opponent's rating to pick a coach, and it
  took that rating by finding the first run of digits in the stored strength
  selection. That selection is a profile name, so it worked only while the name
  happened to spell the Elo out: a profile named for its style or its net, or a
  seeded rung whose `UCI_Elo` had since been edited, gave a rating that was
  wrong or absent with nothing to show it. The rating is now read from the
  profile's own `UCI_Elo`, honouring `UCI_LimitStrength`, so an uncapped profile
  reports no rating rather than a made-up one, and a numeric selection still
  needs no lookup.

- **A coach or agent file that failed to load left no traceback**: a coach or
  AI agent module that raised on import, or a class whose constructor raised,
  was skipped with one warning line holding only the exception's text -- for a
  user file in the `coaches` or `agents` folder, a message such as `name 'foo'
  is not defined` with no file or line to fix. Each such failure is now logged
  as an error with its traceback, and the other coaches and agents still
  register. A class with no id raised nothing, so it is still skipped with a
  warning. The two registries also shared a copy of the same discovery code,
  which now lives in one module.

- **A defect in the coach read as the AI provider being unreachable, and a
  failed hint remark left no trace at all**: the coach service turned any
  exception while sending a request or decoding its reply into "request failed"
  or "not valid JSON", so a bug looked like a network or provider fault. Only
  real failures are converted now -- a `requests` error (each subclasses
  `OSError`) or a body that is not JSON -- and a defect propagates to the
  caller's boundary.
  - The coaching remark for a hint (the ? key) dropped a refused key, an
    exhausted quota or an unreachable provider without logging anything; it is
    now a warning naming the move and the provider's reason. A defect in that
    background job reached only stderr, since no thread exception hook is
    installed; it is now logged with its traceback.
  - The background model-list refresh logged a defect as a one-line warning; it
    is now logged with its traceback.

- **The board's strength picker kept offering profiles that had been edited
  away**: the on-device picker builds its rows from the engine's `.uci` and
  cached them for the life of the process, and nothing dropped that cache when a
  profile was written, renamed, deleted or reset from the web editor. The panel
  went on listing the pre-edit ladder until the app restarted, and picking a rung
  that no longer existed stored a strength that resolved to nothing. Every write
  to an engine's profiles now invalidates that engine's rows -- and only that
  engine's, since rebuilding another's can mean launching its binary.

- **The board's engine picker did not follow installs and uninstalls**: the list
  of playable engines was read once and cached for the life of the board
  process, and nothing outside the tests ever cleared it. Every install,
  uninstall and custom-engine change runs in the web process, so an engine
  installed from the web did not appear in the board's picker, and a removed
  one stayed listed, until the board restarted. The list is now read on every
  call; it costs a few file checks per catalog engine and starts no process.

- **A defect resolving an engine's strengths read like an unprobeable
  engine**: the strength picker rows, the strength shown on the game card and
  in the PGN, and the Elo the Auto coach matches against each caught every
  exception as a warning. A defect gave the picker Default alone -- cached
  until the engine's profiles were next written -- the card the stored
  profile id, and the coach no Elo. An engine that cannot be probed, a config
  that cannot be written, and (for the picker) a profile file that cannot be
  parsed still give those answers with a warning; anything else raises.

- **A defect setting up an installed engine's profiles had no traceback**:
  after an install the engine's `.uci` file is seeded from a probe of its
  binary, and a failure is recorded as the engine not starting after install.
  A config that could not be written and a defect were both also logged as
  one "Unexpected error" warning. A config that cannot be written is now
  recorded like a failed probe, and a defect is logged as an error with its
  traceback and recorded too. The install is still reported as complete.

- **An engine loaded with a strength that no longer existed said nothing about
  it**: a stored strength that matches no profile falls back to the engine-wide
  `[DEFAULT]`, which was the intended safety net but happened without a trace, so
  a slot that had lost its profile looked normal and played at full strength. The
  fallback now names the missing profile in the log, and a strength stored before
  profiles gained generated identities is resolved by its old name or by a
  profile's own name before the fallback is reached.

- **A Hand+Brain game on a fresh install ran the brain's engine with no
  settings**: an engine's strength file is generated the first time it plays,
  but only the engine player generated it; the Hand+Brain player read a file
  that already existed and otherwise configured nothing. The packaged
  Stockfish is never installed through the app, so until an engine game or a
  strength picker had generated its file, the brain ran without its Default
  strength and without the shared Hash and Threads settings. Every
  engine-backed player now resolves the file through one function that
  generates it when absent.

- **Saving an Elo profile asked whether to rename it, every time**: changing
  `UCI_Elo` on a rung named for a different Elo raised a confirmation dialog from
  inside the save, so adjusting the strength of `1000 ELO` could not be saved
  without answering a question about its name. Saving now asks nothing: a rung's
  Elo is stored once and its label is read back from that value, so there is no
  second copy in a name to drift out of step and nothing to reconcile.

- **Rodent IV's playing style was buried and unnamed**: Rodent picks among some
  thirty styles -- Defender, Fischer, Tal -- through a `Personality` option it
  offers once its personalities are installed, and a handshake against the
  installed binary shows that is the only strength axis it advertises (the
  opening-book options are suppressed, because it takes books from the style).
  Because the option is a fixed list rather than a file picker, it was sorted
  into Advanced alongside the evaluation tuning knobs, and it did not appear in
  profile labels at all -- so two profiles differing only in style read
  identically in every strength picker. The style now sits beside the Elo in the
  Strength card and leads the label, giving `Defender: 1700 ELO` for a capped
  profile and `Defender` for an uncapped one. An install whose personalities are
  missing advertises no such option, and its profiles are labelled by Elo as
  before.

- The CA install page's Windows download saved `UniversalChess-CA.pem`.
  Windows Certificate Manager associates `.crt` and `.cer`, not `.pem`, so
  double-clicking the file opened a text editor or the "how do you want to
  open this" dialog instead of the Certificate Import Wizard. Windows now
  gets the same DER `.crt` as Android (`/ca.pem?format=der`, filename
  `UniversalChess-CA.crt`).

- The CPU temperature on the About screen and the System card could read
  -273 °C. The first sensor reading psutil returned was reported as is, and a
  driver that cannot read its sensor reports a value at or below absolute zero
  (Linux's `THERMAL_TEMP_INVALID` is -274 °C; the GitHub Actions runner exposes
  a sensor reading -273.15 °C). Such readings are now skipped in favour of the
  next sensor, still preferring the SoC's `cpu_thermal`, and the temperature
  shows a dash when no sensor has a real reading.

- The System card's Bluetooth advertising row treated BCM43430B0 on kernel
  6.18 as a known fault regardless of BlueZ. That combination only breaks
  advertising when BlueZ still sends the over-long extended-advertising
  command (Raspberry Pi ``5.82-1.1+rpt1``). ``5.82-1.1+rpt2`` backports the
  upstream length fix, so stock advertising works and the install-time
  self-heal correctly leaves the distribution binary in place -- but the card
  kept a red "Known issue" badge. The row now requires a faulty BlueZ as well,
  and treats a patched ``bluetoothd`` as already repaired.

- The System card described none of an Orange Pi's radio. The chip was read out
  of the kernel log by matching a Broadcom part number, which no Allwinner
  kernel prints, so the chip row was blank -- and with no chip named, the
  Bluetooth advertising row had nothing to assess and reported "unknown" too.
  The board profile, which already holds this board's hardware differences, now
  declares the part the Orange Pi Zero 2W was brought up with (`UWE5622`, the
  reason the BlueZ self-heal is gated to Raspberry Pi), and the card falls back
  to it. The kernel log still wins where it speaks, because it names the
  Broadcom stepping the advertising verdict depends on and a profile can only
  name a part for the board as a whole. A part is declared only for the model it
  was observed on, so a board nobody has looked at still reports nothing rather
  than an inherited guess.

- The System card reported "BlueZ stack not determined" on every board the
  self-heal skips. Only the self-heal writes the marker the row reads, and it
  now declines to run on anything other than a Raspberry Pi, so an Orange Pi had
  no marker while plainly running the distribution's `bluetoothd`. The row now
  falls back to reading the disk: substituting a binary means diverting the
  stock one aside, so a `bluetoothd` with no diversion beside it is the stock
  stack. A diversion found without a marker still reports the patched stack and
  its warning, because the notice that a binary receives no distribution
  security updates must not depend on a state file that can be wiped. "Not
  determined" is now reserved for a host with no `bluetoothd` at all.

- The System card's Wi-Fi firmware row was blank on every board that is not a
  Raspberry Pi. It reported the version of one hardcoded package,
  `firmware-brcm80211`, which Armbian does not install: an Orange Pi Zero 2W
  loads `/lib/firmware/uwe5622/wcnmodem.bin` from `armbian-firmware`. The row now
  reports the first of the known firmware packages that dpkg says is installed,
  ordered so a board carrying both still names the one specific to its radio, and
  shows the package beside the version -- a version alone does not say what to
  upgrade. Installation is now judged by the package's dpkg status rather than by
  a stanza existing, because dpkg keeps the stanza and its version for a package
  removed without being purged, and lists packages it merely knows about. That
  board lists `firmware-brcm80211` without having it, so name-matching alone
  would have reported Broadcom firmware absent from the disk.

- Top-of-page status banners (a pending update, a running install, background)
  activity) sat in normal document flow above a sticky navbar, so they
  scrolled off as soon as the page left the top. They now stick with the
  navbar and stay visible while they are showing.

- Opening a web page while the board was unreachable showed a developer
  setup note (`vite.config.ts`, `run-react`) or the browser's "Failed to
  fetch", with no Retry. Those screens now explain that the board cannot
  be reached and offer Retry and Reload. Retry also runs when the navbar
  connection status returns to Connected (the same signal after a reboot
  or brief outage), so the error card and Connectivity/account load
  failures do not stay up until the user clicks.

- `deploy-to-pi.sh` could not copy onto a board whose SSH user has no
  passwordless sudo for rsync -- the stock state after the package install,
  whose tree is root-owned. The transfer ran `sudo rsync` as rsync's remote
  command, which has no TTY, so even a real terminal printed "a terminal is
  required to read the password" and aborted. When `sudo -n` is denied, the
  tree is now staged into that user's home and a single `ssh -t sudo rsync`
  installs it, so the password prompt can appear. Boards that already have
  passwordless sudo keep the direct elevated transfer.

- Settings claimed "You're running the latest version" when the update check
  could not reach GitHub -- no DNS, no route, the USB-gadget Client case with
  Internet Sharing not actually forwarding. A failed fetch used to look the
  same as "no newer release" (HTTP 200, `update_available: false`), so the
  confirmation was shown on a board that was behind. A failed check is now a
  503, the confirmation is withheld, and the page reports that the check
  failed. The board's Check for Updates splash reports the same failure
  instead of "Up to date".

- A board running a nightly build reported the Stable channel and followed it.
  The channel was stored in `update-state.json` as a preference defaulting to
  `stable`, and nothing ever compared it with the build that was installed, so a
  board flashed or sideloaded with a nightly read Stable in Settings and in the
  board's Updates menu, filtered every nightly release out of the check, and was
  offered the stable release -- which compares as newer, because a
  `nightly-<stamp>-<sha>` tag parses to no version numbers at all. Installing it
  declared a channel switch, so the board left the nightly channel without being
  asked. The channel is now read from the installed build, which names its
  channel both in the release tag written to `/opt/universalchess/VERSION` and in
  its dpkg version. The stored field now records only a switch the user has
  selected and not yet installed, and is dropped once the matching build is
  running: a selection still survives a restart while it is pending, and once it
  is carried out the board follows what it runs. Existing state files are
  reconciled once as they load -- a nightly recorded on a stable board can only
  have been chosen, so it is kept; any other combination defers to the installed
  build -- because applying that correction on every start would revert a nightly
  board's deliberate move to stable before it could be installed. Re-selecting
  the channel a board already runs also no longer discards a downloaded update
  that was waiting to be installed.

- Long-press OK on a highlighted move never opened Take back / New game from
  this position. The handler called `PlayerManager.supports_takeback` as a
  method; it is a bool property, so the events thread logged
  `'bool' object is not callable` and swallowed the key. The overlay now
  reads the property.

- Confirming Take back required pressing OK twice. A held OK still fires
  LONG_TICK at the 1s beep (the overlay appears while the button is down, so
  the hold is audible and visible). A latch meant to ignore that hold's
  release was never cleared when the wait loop consumed it, so the next
  short OK -- selecting the highlighted Take back row -- was discarded as a
  stale key-up. The matching release is ignored because the long-press
  already fired; unpaired leftover key-ups (bounce) are not taps; the next
  complete press is.

- New game from a highlighted move started from that ply's FEN with an empty
  history, and wrote no database row until a later move was played. It now
  copies the moves through that ply into a fresh recorded game (the same path
  as Play Game from here on the web). The original game stays in progress so
  Games can resume it. The source plies' evaluations are copied onto the new
  rows as well: resume resets the live analysis cache and restores the graph
  from `GameMove.eval_score`, so omitting them left the new game's graph empty.

- Copying a history into a new game (Play Game from here, or New game from a
  highlighted move) logged a start position or move that cannot replay as an
  error. That input comes from the web review page or the board, and the copy
  is refused before anything is written, so the board's log reported a
  rejected request as a fault. An invalid start FEN, a malformed move and an
  illegal move are now each one warning naming the input.

- `tools/sd-card-setup/enable_usb_gadget.py` prepared a Shared-mode card while
  documenting a Client one. `rpi-usb-gadget on`, which the card's `runcmd`
  invokes, does not select either mode: it creates both NetworkManager profiles,
  activates `USB Gadget (shared)` with `connection.autoconnect yes`, leaves
  `USB Gadget (client)` at `no`, and enables `rpi-usb-gadget-ics.service` to move
  between the two according to whether the host appears to be offering Internet
  Sharing. A card prepared by the tool came up serving DHCP from
  `10.12.194.3-14` on `10.12.194.1`, with no route to the internet -- so the
  board could be reached but could not install anything, which is what preparing
  the card was for. The card now follows `on -f` with the commands that pin a
  mode: stop the watcher, set `connection.autoconnect` on both profiles, and
  activate the wanted one. Both profiles are named because setting only one
  leaves the other autoconnecting, and which NetworkManager then picks for `usb0`
  on the next boot is a race. Client is the default; `--shared` selects the other
  mode, and re-running with a different choice replaces the previous mode's
  commands rather than adding to them. `--auto` is the third option and pins
  nothing: it writes `systemctl enable --now rpi-usb-gadget-ics.service` and
  leaves the watcher to keep choosing, which is there to test the vendor
  behaviour against a pinned mode rather than to make a board more reliable --
  that watcher is what returned a Client preference as Shared after a reboot, and
  a switch to Shared can hand the host a route and DNS pointing at a Pi with no
  route out. The two flags are mutually exclusive, and the closing report
  describes the mode that was chosen: which addresses work, what the host must
  provide in Client, what it must not do in Shared, and that the mode is
  unsettled in Auto. `--shared` also skips the host DNS check, which waits for an
  interface a Shared-mode card never causes the host to create.

- A card prepared by `tools/sd-card-setup/enable_usb_gadget.py` was reachable
  over USB on its first boot and could stop being reachable on a later one.
  NetworkManager's own `85-nm-unmanaged.rules` marks every `DEVTYPE=="gadget"`
  interface unmanaged, and `rpi-usb-gadget` answers that with `nmcli device set
  usb0 managed yes` -- runtime state that does not survive a reboot. What carried
  a stock image across one was the generic `netplan-eth0` profile cloud-init
  generates, whose empty match happens to cover `usb0`; that is an accident of
  the image, and applying Client or Shared mode deletes that profile, because the
  same empty match otherwise claims the gadget as a DHCP client and fights
  Shared, where the Pi serves DHCP. With it gone `usb0` stayed at `STATE 10
  (unmanaged)`, `REASON 77 (unmanaged via udev rule)`: the cable enumerated and
  the link never got an address. The card now writes
  `/etc/NetworkManager/conf.d/90-uc-usb-gadget-managed.conf` through cloud-init
  `write_files`, claiming `usb0` regardless of what else exists, and the
  universal-chess package installs the identical file at the same path so a
  prepared card and an installed board are in the same state. The file is shown
  in full in the confirmation diff rather than elided like the DNS diagnostic.

- Leaving a position game dropped the user at the category list rather than at
  the position that had just been played. The Positions menu records the chosen
  category and position through a list the caller supplies, and both callers built
  that list fresh on every call, so the record was written into a value that was
  immediately discarded and the return path found nothing to return to. The board
  keeps one record for the life of the process, so the list reopens on the
  position played, and both entry points share it.

- Settings → Connectivity → Accounts showed "No accounts yet" to anyone who was
  not signed in, even when accounts were already saved on the board. The list
  endpoint requires authentication; a 401 used to be treated as a successful
  empty load, so the empty-state copy appeared and hid real accounts behind a
  confident claim. An unauthorized list no longer claims emptiness: the card
  offers Sign in (shared login dialog, then refetch) instead of forcing a login
  dialog on every anonymous page view, and "No accounts yet" is reserved for an
  authenticated empty list. Adding an account still prompts for login when
  needed. The same false-empty path hit Settings → Players: an online player's
  Account picker collapsed to "Default account" alone, with no way to sign in
  from that row. It now distinguishes unauthorized and failed reads from an
  empty store, offers Sign in or Retry, and only shows the Default/saved options
  after a successful authenticated load.

- The clock in the browser read minutes away from the board's own screen, but
  only for the player on move: a ten-minute clock showed five, then snapped back
  to the correct time the instant that player moved, with the error passing to
  the opponent. The board pushes a clock snapshot roughly once a second and the
  browser ages the running side between pushes so the countdown looks smooth.
  That aging subtracted the timestamp the board stamped on the snapshot from the
  browser's own clock -- two unsynchronised machines. The board is an RTC-less
  Pi, and over a USB link to a laptop it has no time source at all, so its clock
  sat several minutes off and the whole gap landed on whichever side was
  ticking. (A board running fast produced the opposite symptom: the active clock
  simply stopped moving.) The browser now measures the gap against its own
  monotonic timer, so the countdown is correct however far the board's clock has
  drifted. The board's screen was never affected -- it reads the clock directly
  and does no interpolation.

- Every load of the Settings page made the board fork a process and make a DBus
  round trip, just to report whether network time is switched on, and the board
  repeated it on every rebuild of its System menu. The endpoint that does this
  needs no authentication, so any client on the network could ask a Pi Zero to
  fork at will. Those flags change rarely, and almost always because the board
  itself changed them, so the reading is now held for five seconds and the
  repeated reads collapse to one. The clock reading itself is still taken live on
  every call -- it is the number the Device Clock card displays and the basis of
  the drift it reports, so holding it would show the same instant twice and
  understate the drift. Changing network time or setting the clock drops the held
  reading immediately, whether the change succeeded or not, since a failure can
  still have altered the state.

- The board showed nothing for the first two minutes after power-on, most of it
  spent waiting for something it does not use. The service was ordered after the
  network, which is only considered up once NetworkManager reports ready -- and
  on a Pi Zero that takes around fifty seconds, because NetworkManager rebuilds
  every stored network profile at each boot, including profiles for adapters the
  board does not have. Driving the screen and the chess board needs none of
  that: they are wired to the Pi directly. The service no longer waits, so the
  splash screen appears while the network is still coming up rather than after.
  Nothing about the network configuration itself is changed, so Wi-Fi boards are
  unaffected. The web interface still waits, since there is nobody to serve
  until the network exists.

- Loading the saved game settings took half a minute on a Pi Zero, stalling
  startup with the splash screen already showing. Reading one setting parsed the
  configuration file twice over and the packaged defaults once more, and a read
  of an absent key rewrote the live configuration to insert it -- so a read was
  not even a read. Settings are fetched a key at a time, which multiplied that
  cost by every key in a section. Reads no longer write, the packaged defaults
  are parsed once and kept, and a whole section is now read in a single parse.
  Loading the game settings went from 32.8 seconds to 0.7 seconds.

- The board spent five seconds of every startup rediscovering which display it
  has. A V1 panel wires its BUSY line the opposite way round, so the driver the
  board tries first can never succeed on one, and waits out its full timeout
  before falling back to the driver that does work. The answer was already being
  written to disk at the end of every startup and then ignored by the next one.
  Startup now tries the controller that last drove the panel first, which takes
  display initialization on a V1 board from 5.6 seconds to 0.5 seconds. The
  fallback is kept in both directions and needs no configuration, so swapping
  the panel -- or restoring a configuration taken from a different board --
  corrects itself on the next startup instead of leaving the screen blank.

- A board that was asleep when the app started was never found again, and the
  only cure was restarting the service. Discovery sends a wake pair and one
  address request, and every path that repeats them is reached only from a packet
  the board itself sent -- so a board that answers nothing was probed exactly
  once. Startup gave up after its three attempts and the app then polled address
  0x00/0x00 for the rest of the session, logging a request timeout every seven
  seconds, while the board sat awake beside it. Waking the board with its own
  power button after startup landed there, as did a board whose controller comes
  up slowly. Discovery now re-probes every ten seconds until the board answers,
  clearing any half-discovered address first so a retry does not depend on how
  far the previous attempt got, and stops as soon as discovery succeeds so a
  working board is never disturbed mid-session. The three startup attempts remain
  and still bound how long the splash waits, because recreating the controller
  reopens the serial port and a bare re-probe cannot; they no longer decide
  whether the board is ever found.

- BACK during a Lichess seek (or the connected splash before the first
  move) killed the app. `is_game_in_progress` is true only after a move, so
  BACK was treated as "no game" and `_return_to_menu` ran while
  `_start_game_mode` was still in `LichessPlayer.start()` (network auth on
  that thread). `protocol_manager` was already None when the start path
  called `set_on_promotion_needed`, which raised `AttributeError`; cleanup
  exited 0 and systemd left the unit inactive. BACK at ply 0 against a
  remote player now goes to the session handler (cancel seek, or the abort
  menu once the stream has accepted). If start is torn down mid-authenticate,
  `_start_game_mode` returns instead of touching the manager.

- Opening Challenges on the Lichess menu with a token that had `board:play`
  but not `challenge:read` showed a truncated HTTP 403 dump. Lichess returns
  403 `Missing scope: challenge:read` for `GET /api/challenge` (not 401);
  the panel only mapped 401 to a permission error. Challenges and Ongoing
  now name the missing scope, and the token-field help lists `board:play`,
  `challenge:read`, and `challenge:write`. Those errors (and the other Lichess
  failures: no token, start failed, unreachable server) were a one-row menu
  whose only entry was not selectable, so the copy was truncated and no key
  dismissed it. They are now a full-screen splash with the message and
  "Press any button"; any key (or 30s idle) returns to the menu.

- Starting a Lichess challenge (or New Game / Ongoing) from Players → Lichess
  Settings left the player-menu rows on the e-paper where the board should be;
  the analysis widget still painted below. The lobby started the game while
  those nested menus were still looping, returned `True` (not a break and not
  `START_GAME`), and the engine dropped the result so Players redrew over the
  board. The lobby now only stashes the join and returns `START_GAME`; nested
  menus unwind and Settings starts the game on a clear panel.

- Pressing New Game on the e-paper Lichess menu killed the app and left the
  last frame on the panel. A dedicated `start_lichess_game_service` imported
  `ProtocolManager` and `ControllerManager` from paths that do not exist; the
  `ModuleNotFoundError` was uncaught on the menu thread, so the main loop
  exited into cleanup with status 0 and systemd `Restart=on-failure` left the
  process dead. That launcher is gone: New Game uses the same PLAY path as
  Human vs Engine, a start failure is shown as an error instead of taking the
  process down, and an uncaught exception in the main loop now exits 1 so the
  unit restarts.

- **An exception from any menu action ended the app**: an action is what a
  menu row runs, such as opening the Chromecast menu, downloading an update,
  or joining a WiFi network. An exception leaving one reached the main loop's
  handler, which ended the process until systemd restarted it. Only the menus
  that carried a handler of their own stayed up. Every action now runs inside
  one boundary that logs the exception with its traceback, shows "Something
  went wrong" until a key is pressed or 30 seconds pass, and returns to the
  menu the row was chosen from. A web command, which unwinds the menus on
  purpose, still reaches the main loop. The Chromecast and Updates menus' own
  handlers are gone, so a defect there is no longer shown as "Discovery
  failed", "Streaming failed", or "Download failed", which read as a network
  fault.

- Starting a Lichess game never showed a waiting splash (or "Connecting..." /
  "Loading Challenge..."). The dedicated Lichess menu added a splash with
  `add_widget` and did not wait for the e-paper, then constructed
  `DisplayManager`, whose first paint `clear_widgets` and draws the chess board
  -- wiping the splash before it appeared. PLAY with a Lichess player skipped
  the splash entirely. The waiting splash ("Waiting for game") is now shown
  through `show_fullscreen_splash` (which waits for the frame) and game widgets
  are deferred until the stream connects.

- The Lichess wait splash named only the path (Waiting / Connecting / Loading
  Challenge), so clock, rated, color, host:user, and rating range were hidden
  until an opponent appeared. The splash now lists those seek fields. Join of
  an ongoing game or challenge still omits the dummy 10+5 `LichessSeek` stores
  when the remote clock is already set. BACK during seek left the wait copy on
  screen while `stop_players` ran for several seconds, so the key looked
  ignored. The splash switches to "Exiting..." and waits for that frame before
  teardown.

- Setting the pieces back to the start during a Lichess game reset only the
  local board. The same `LichessPlayer` kept streaming the old remote game
  (`on_new_game` only logged), no new seek ran, and the waiting splash never
  appeared. A board-reset now leaves the remote game (abort, or resign if abort
  is no longer allowed) and rebuilds through `_start_game_mode`, which seeks a
  new opponent and shows "Waiting for game".

- **Setting up start after a Lichess seek connected cancelled the remote game**:
  The opponent can join while the pieces are still unset. Completing the
  starting setup then matched the live ply-0 position, but starting-position
  detection ran before that match and treated it as a board-reset new game:
  the remote game was abandoned and a local one started in its place.
  Physical start that already matches the live occupancy now continues that
  game (correction exits, clocks stay). Start while the live game has moved
  is still a new-game gesture.

- The screen went blank between the boot splash and the main menu, and again on
  entering a game, which looked like a fault rather than a transition. Every
  screen change clears the old contents and adds the new, but clearing also drew
  the status bar, so the transition sent the panel two images: one holding nothing
  but the 16-pixel status bar, then the real screen. Building the next screen
  takes long enough that the empty one was usually drawn first. Clearing now only
  discards the old contents without drawing, so a transition paints one image that
  already has the new screen in it.

- A game exported to PGN could not be replayed from the position it declared.
  Chess960 games and games started with "play from here" were exported from the
  standard opening regardless of the position they actually began from, because
  the exporter never read the stored start position or the variant. Adding moves
  to a game does not validate them, so the result was a well-formed file holding
  an impossible game. The board is now set up from the stored position and
  variant, and a move that is illegal in its position ends the export there
  rather than extending a corrupted game.

- `deploy-to-pi.sh` could report a completed deploy having transferred nothing.
  The install tree is deliberately root-owned (see Security), the transfer ran
  without elevation, and its output was piped through a filter that discarded
  the permission errors while forcing a successful exit status. The service was
  then restarted against unchanged code and reported healthy, so a board could
  run stale code for an entire debugging session. The transfer now runs with the
  elevation a root-owned tree requires, and a failure stops the deploy with the
  transfer's own exit status rather than restarting anything. Ownership is no
  longer taken from the sending machine either: the previous flags told a root
  receiver to stamp the developer's own numeric user and group onto every file,
  which silently undid the root ownership the passwordless-sudo grants rely on.
  The runtime data directories are handed back to the service account after each
  transfer, matching what installing the package does.

- The web interface could die as it started and come back only because systemd
  restarted it, leaving the page unreachable in the meantime. The board rewrites
  the e-paper screenshot in place on every panel refresh, and the web process
  decoded that file while loading, so a start that landed mid-rewrite raised on a
  half-written image and killed the process before it began serving. Loading
  takes around 70 seconds on the board's single core, so the window was a wide
  one. The decode was redundant as well as fragile: the only feature that uses
  the cached screenshot -- the Chromecast layout that shows the board's screen
  beside the position -- already reloads it whenever the file changes and already
  copes with a screenshot it cannot read. Reading it at startup added a way to
  fail and nothing else.

- `deploy-to-pi.sh` could report a completed deploy while the board was
  crash-looping on the code it had just shipped; the startup crash above reached
  a board that way. Its check waited three seconds and asked systemd whether the
  services were running, which on this hardware happened well before the web
  interface had finished loading, and because both services are configured to
  restart automatically, one that crashes reports itself running again moments
  later -- a crash loop was indistinguishable from health. The deploy now waits
  for the web interface to actually answer a request, for up to four minutes, and
  fails if either service restarts while it waits, so a reported success means
  the shipped code loaded and served. A failure reports the service's own log
  next to the journal, because the application writes to a log file rather than
  the journal, which is why the previous check's search of the journal found
  nothing to report. Its exit status distinguishes a service that never came up
  from one that came up and died.

- An engine player could stop moving for the rest of the session after a restart
  on a busy board, leaving the board waiting for a move that never came. Two
  faults combined. Where two consumers want the same engine, the second waits for
  the first one's load instead of starting a duplicate, but that wait gave up
  after 60 seconds and could not tell a load still running from one that had
  failed -- on a single-core board still finishing an update, loading Stockfish
  took 67 seconds, so it reported a failure that never happened. The waiter now
  distinguishes the two, and waits long enough to cover a load that slow. The
  player then treated the reported failure as final, so an engine that finished
  loading moments later was never picked up; a failed load is now retried, up to
  a bounded number of attempts, when a move is next requested.

- After updating, a board could come back with the chess board undetected and
  the main service restarting every thirteen seconds. Making the install tree
  root-owned (see Security) collided with the service still running from that
  directory: lgpio creates a notification FIFO in the process working directory
  the moment `RPi.GPIO` is imported, and the account the board runs as can no
  longer write there. The import failed, so the process died before it ever
  opened the serial port -- the board was not detected because nothing was left
  running to look for it. The service now works from `/run/universalchess`,
  which is created for that account on every boot, so no stale FIFO survives a
  restart either. Widening the tree's permissions would have undone the
  privilege boundary, so the working directory is what moved.
- The two service logs were overwritten from the beginning on every restart
  instead of being appended to, which left each file carrying a fresh timestamp
  over hours-old contents. Reading the end of a log showed history rather than
  what had just happened, which is exactly backwards during an incident. Both
  are now appended to and rotated, so they stay readable without growing without
  bound on the SD card.
- Powering the Pi off killed a running engine install outright, leaving a
  part-written build tree that came back only as an "interrupted" install. A
  source build can hold the better part of an hour, and the idle timeout can fire
  in the middle of one. Shutdown and reboot now ask the install to stop first and
  wait for it to wind down, so it records a real resume point and is picked up
  where it left off. The wait watches the persisted state rather than the reply
  to the request, because an accepted stop only sets the cancel flag -- the build
  still has to reach a command boundary and write the resume point. It is bounded
  at twenty seconds and the power-off proceeds regardless: a shutdown that hangs
  on a build that will not unwind is worse than one that gives up, and startup
  reconciliation still recovers what was reached. The board asks the web, which
  owns installs, over the socket that already connects them; the web stops the
  install itself only when the board is not running to do it.
- The shutdown hook that exists to sleep the Centaur controller when the app is
  not running had never once worked, so a board whose app had crashed or been
  stopped kept its controller powered after the Pi shut down and drained the
  controller's own battery. `board.controller` is only ever assigned by
  `init_board`, which runs in the main service; the hook runs in its own process,
  so the global was `None` there and every attempt failed on
  `'NoneType' object has no attribute 'sleep'` -- twenty-six consecutive
  shutdowns on the development board, none successful. The hook now initialises a
  controller for itself, bounded so an absent or sleeping board cannot hold
  shutdown open, and its unit carries an explicit `TimeoutStartSec` instead of
  inheriting `infinity`. The two sleepers also stopped working against each
  other: the main service tried to disarm the hook with `systemctl stop`, which
  does nothing to an inactive `oneshot` that `shutdown.target` then pulls in
  anyway, so on a clean shutdown the hook still ran and logged "battery may
  drain" about a controller the main service had already slept correctly.
  Whichever process sleeps the controller now records it under
  `/run/universalchess`, which is emptied every boot, and the hook exits
  immediately when it finds that record -- so the warning now appears only when a
  controller really was left powered. The hook also defers while the main service
  is still running, because a hook that can now open a controller of its own must
  not open a second connection to the serial port the running service holds; a
  service state it cannot read counts as not running, since refusing to sleep is
  the one outcome this hook exists to prevent. Making the hook work exposed what
  it was wired to: it was pulled in by `shutdown.target`, which is reached by
  reboot, kexec and soft-reboot as well as by power-off. The controller is the
  board's power manager and answers the sleep command by cutting power to the Pi,
  which is why the app itself sleeps it only when shutting down and never when
  rebooting -- so a working hook on that wiring would have turned every reboot,
  including Reboot from the menu and the web, into a power-off that left the board
  dark until someone pressed the power button. The unit is now wanted by
  `poweroff.target` and `halt.target` alone, and installation removes the
  `shutdown.target` link that earlier releases created, since enabling a unit
  never retires symlinks an older `[Install]` section left behind. A power-off
  on a real board then showed the hook still leaving the controller awake, for a
  second reason: a start job carries no ordering against a concurrent stop job,
  so the hook ran while the main service was still `deactivating` with its main
  PID alive and holding the serial port. It therefore stood down in favour of a
  service that had been stopped by systemd rather than by a menu shutdown and so
  would never sleep the controller. The unit is now ordered
  `After=universal-chess.service`, which a probe pair measured mid-shutdown as
  the difference between finding that service `deactivating` and finding it
  `inactive` with no process left; standing down is logged as a warning naming
  the consequence, because it now describes a controller nobody will sleep.
  What let the original defect hide for so long was that the hook's only record
  of it went to the journal, which Raspberry Pi OS keeps in RAM
  (`Storage=volatile`), so each failure was erased by the boot that followed it.
  The hook now files its outcome in the Event Log under Settings, which lives in
  /var/lib and survives: a fallback sleep it performed, a controller it could not
  get an acknowledgement from, and a shutdown it stood down for. The ordinary
  power-off, where the app slept the controller itself, still records nothing --
  that path is every normal shutdown and would bury the log in routine lines.
- Reboot and Shutdown did nothing on a board whose service user has no blanket
  passwordless sudo. Both actions -- from the Power menu and from the web -- end
  in `platform/system_power.py` running `sudo systemctl reboot` or
  `sudo systemctl poweroff`, and the package granted neither. It wires
  passwordless sudo for every other privileged action (chpasswd, bt-admin, the
  updater, the clock, the USB gadget helper) and for exactly one systemctl form,
  `restart universal-chess.service`, so the power commands fell through to a
  password prompt with no TTY behind them and were denied. The Raspberry Pi
  stayed up while the app completed its own cleanup and exited, which looked
  like the menu had merely killed the board software. Installation now writes
  `/etc/sudoers.d/universal-chess-power` granting those two commands, each
  pinned with its verb -- a bare `systemctl` grant would be root over every unit
  -- and validated with `visudo` like the other drop-ins. It is a separate file
  from the restart grant, which is written truncating and would otherwise erase
  it. Boards where an operator had added a blanket NOPASSWD rule by hand never
  saw the defect, which is why it survived to now.
- Wi-Fi was wholly non-functional on such a board, for the same reason and
  invisibly. Every Wi-Fi action needs root -- the scan runs `iwlist`, connect and
  forget run `nmcli`, the radio switch runs `rfkill` -- and none of them was
  granted, so each was denied. Because no caller read the exit status, all of it
  was reported as success: the network list came back empty as though no access
  point were in range, connecting appeared to work and changed nothing, and the
  radio toggle moved in the UI while the radio never moved. Those actions now go
  through one pinned helper, `scripts/uc-wifi-admin`, which the package grants
  passwordless sudo on and which performs only those operations; granting `nmcli`
  itself would be control over every connection on the board, and `rfkill` over
  every radio. The helper's exit status now reaches the caller, so a real failure
  is reported as one. It also takes the passphrase on stdin and passes it to
  NetworkManager through a 0600 file that is removed before it returns, where the
  WPA2 fallback path previously put the passphrase on a command line any local
  user could read from `ps`.
- `scripts/check-updates.sh --install` no longer prints a permission error in the
  middle of a successful install. apt drops privileges to its `_apt` user for the
  acquire step even when the "download" is copying a local file into place, and
  the `mktemp -d` staging directory is 0700, so `_apt` could not traverse it: apt
  reported `couldn't be accessed by user '_apt' ... (13: Permission denied)` and
  redid the copy as root. Nothing was broken, which is the problem -- it read as a
  failure partway through an operation that had worked, on every update. The
  staging directory is now made traversable so apt keeps its own sandbox rather
  than escalating. Only the mode changes; the directory stays owned by the
  invoking user, so no other local user can substitute the package between the
  download and the install.
- Bluetooth startup no longer attempts `sudo service rfcomm stop`. The legacy
  `rfcomm.service` it aimed at is disabled and stopped by the package install, so
  there was nothing left for a runtime stop to do, and the call was never granted
  -- on a board without a blanket passwordless rule it only cost a failed sudo
  authentication and the pause that went with it, on every startup, before the
  RFCOMM channel could be bound. What actually holds the channel is a stray
  `rfcomm` process, and the sweep that clears those is unchanged.
- Every privileged command the product runs is now checked against the grants the
  package installs, by a test that parses both sides -- the `sudo` invocations out
  of the application's syntax trees and the `NOPASSWD` rules out of the postinst.
  Nothing connected the two before, which is how the power and Wi-Fi defects
  above reached a release: the grants live in a shell script and the calls live in
  argv lists spread across the package, and reviewing that by eye does not work
  (the first audit written by hand missed the `rfkill` calls for using single
  quotes and the `os.system` calls for not being argv lists). Call sites that are
  deliberately ungranted are listed with their reasons, and a listed site that has
  gone away fails the test too, so the list cannot become cover for a call that
  comes back. The commands that were already granted now run under `sudo -n`, so
  a missing grant fails immediately instead of waiting on a password prompt no
  service can answer.
- A board that could not read its battery powered itself off after fifteen idle
  minutes, ending any engine install that was running. The idle power-off exists
  to save the battery, and the power source is known only from the baseboard's
  five-second `DGT_SEND_BATTERY_INFO` poll: when that request times out -- no
  baseboard attached, or a dead serial link -- the poll records nothing, and the
  charger flag it never wrote was a plain `False`, which reads as "on battery".
  A mains-fed Raspberry Pi with no battery at all was therefore given a
  battery-saving shutdown. The power source is now a three-way state, so a board
  that has never reported one does not power off, for the same reason
  `WIFI_ABSENT` is not `WIFI_DISABLED`: not having been told is not a reading.
  Silence *after* a reading keeps the last known source, because a board that
  reported "on battery" and then lost its link may really be on a battery and
  must still power off. The charger flag the status bar and web payload read is
  unchanged, so no indicator behaves differently.
- After a board power cycle the Safari PWA could stay on an empty battery glyph
  (and a stalled clock) until several manual reloads. The live `/events` stream
  only seeded game state on connect, wake only forced a new EventSource when the
  prior one was already `CLOSED` (Safari often left it stuck in `CONNECTING`),
  and the battery indicator's one-shot mount fetch often landed before the board
  had a reading. Connect now also seeds or pulls battery and clock snapshots, a
  foreground/`online` wake always opens a fresh stream, and the battery indicator
  re-fetches while connected and still unknown.
- Settings → System → Power left "Shutting down. The web interface is now
  unavailable." (and the matching reboot copy) on screen after the board was
  back and the navbar already read Connected. Shutdown and reboot return success
  before the drop, and the SPA stays on that page through the outage, so the
  banner was still claiming the UI was gone. A successful Power outcome now
  clears when connection status returns to Connected after having left it; a
  failed action is left in place.
- Changing a player's engine (or other player-defining setting) from the web did
  not take effect in the next game: a board-reset new game restarts play in place
  and reused the player objects built when the game first started, so the old
  engine kept playing. The running game's player configuration is now captured as
  a signature; when it differs from the current settings, the next new game (board
  reset or menu PLAY) rebuilds the players so the new engine is loaded.
- Web UI engine install never started and the progress notice spun forever: the
  React Settings page posted to `/api/engines/{install,uninstall}/<name>` with no
  body, but the backend expects `POST /api/engines/{install,uninstall}` with the
  engine name in the JSON body, so every request 404'd. The page now uses the
  correct contract, polls `/api/engines/status`, surfaces failures, shows
  `Installing <name>...` on the button with the "may take several minutes" notice
  beside it, and restores the in-progress state after a page reload
- Source-build progress reported far too much done and far too little time left:
  a Reckless install showed 94% and "less than a minute remaining" at its 17th
  module of ~120, with most of an hour still to run. Three causes, each fixed:
  the completed fraction divided by the units already sampled rather than by all
  of them, and since every sampled unit but the one compiling is finished, that
  ratio was near 1 from the third unit onwards; a Rust build's units were counted
  as `.rs` files when `rustc` compiles a whole crate per invocation, inflating a
  36-crate build to ~120 units and naming every crate `lib.rs`; and the compile
  rate was measured from the start of the build command, charging Reckless's
  rustup bootstrap and cargo registry fetch to every unit still to come. The
  remaining time is also withdrawn, rather than repeated, once the module in
  flight has run longer than the whole projection allows -- the case of a final
  fat-LTO crate that outlasts the 35 before it
- Engine timeout issues on Raspberry Pi (removed default timeouts)
- Multiple engine instance conflicts (via EngineRegistry)
- dpkg lock conflicts during installation
- Various build script path issues

### Security

- **The install directory is no longer writable by the service user**: everything
  under `/opt/universalchess` was owned by the account the board and web app run
  as. That included `scripts/`, whose helpers each have a passwordless sudo
  grant -- so anything able to write a file as that user could replace a helper
  and have root run it. Code, scripts and the virtualenv are now root-owned, and
  only the directories the product genuinely writes (`config`, `db`, `engines`,
  `tmp`, `web/static`, `pending-updates`) belong to the service user. The upgrade
  resets ownership, so boards that were already exposed are corrected rather than
  left as they were.
  - TLS material stays root-owned, so the certificate authority and server
    private keys can no longer be read or replaced by the web process. The
    certificate download and iOS profile still work, as those read only the
    public certificate.
  - Python bytecode is now compiled during installation. It was previously
    written on first import, which a root-owned tree no longer permits, and
    without precompilation every startup would re-parse every module.
- **Updates must be signed to install**: the updater downloads into a directory
  the service user can write, and the root helper installs whatever is there, so
  a checksum from that same directory proved nothing. Releases now carry a
  detached signature over `SHA256SUMS.txt`, and the root helper verifies it
  against a keyring shipped inside the package before the package is allowed to
  run any code. A missing keyring, manifest or signature refuses the install
  rather than skipping the check.
  - The helper also refuses a version older than the one installed, so a genuine
    but outdated release cannot be used to reintroduce a fixed issue. Deliberate
    stable/nightly switches remain possible.
  - The build refuses to produce a package without the signing keyring, since
    such a package would install and then be unable to verify any later update.
- **Downloads are verified before they are staged**: `.deb` downloads are checked
  against the release's published checksums and discarded on any mismatch,
  missing entry or unfetchable manifest. Previously the file was downloaded and
  installed as root with no integrity check at all.
- **Python dependencies now ship inside the package**: installing fetched them
  from PyPI and ran them as root, so the code a board ended up with was whatever
  the index served that day -- the package was verified end to end and then
  pulled unverified code into itself. The wheels now travel inside the signed
  `.deb`, pinned to exact versions and hashes, and the install no longer contacts
  an index at all. Installs are faster on the slowest hardware as a result: the
  chess library had no published wheel, so every board downloaded six megabytes
  of source and compiled it.
  - Three dependencies nothing imports were removed, one of which was compiled
    from source on every Pi Zero install for a library the product never calls.
  - Pinning those versions also froze them, so security fixes no longer arrive by
    themselves. Vulnerability alerting now covers the pinned set, and a workflow
    re-resolves the whole closure on a schedule or on demand, verifying offline
    that the result still installs before proposing it.
    - That refresh has now delivered its first update, moving `webencodings` from
      0.5.1 to 0.6.1. The package had been silent since April 2017, and a
      long-dormant dependency suddenly publishing is also what a hijacked one
      looks like, so the artifact's publisher attestation was checked against the
      upstream project before the update was accepted, not just its hash against
      the index. The two consumers in the closure use four functions between them,
      all still present; the modules the release deletes are imported by nothing
      the package ships.
    - Later refreshes are not recorded here individually. Which version of a
      vendored library a board runs is not something a board can show, so the
      generated commit names the pins it moved and declares that no entry is
      owed, which keeps the omission visible to the changelog audit rather than
      silent. A refresh that resolves an advisory is owed an entry and gets one;
      the generator cannot tell that case from routine drift, so the judgement is
      made when the pull request is reviewed.
    - The refresh that moved `cairosvg` from 2.9.0 to 2.9.1 resolves one, a
      high-severity denial of service in which parsing a crafted SVG `<path>`
      takes quadratic time. The board was not reachable through it: `cairosvg`
      rasterises only the twelve piece images `python-chess` generates from fixed
      piece codes, never an SVG taken from a request. The same refresh moved
      `python-pam` from 2.0.2 to 2.1.0 as routine drift.
- **The Lichess API token is no longer disclosed**: the settings endpoint
  returned it in clear text without authentication. It is now redacted, and
  saving settings without it leaves the stored token unchanged rather than
  erasing it.
- **Web coach endpoints no longer generate on request**: unauthenticated callers
  could trigger model calls. The statement endpoint now only returns what the
  board already produced, the tip endpoint is removed, and the model list
  requires authentication.
- **Stored games require a login to read**: the games list, a game's PGN, its
  positions and its GIF were served to anyone on the network. A record names
  both players and dates the game, so the history showed who plays on the board
  and when. They now require the same login as deleting a game, and the Games
  and Analyze pages show a Sign in prompt in their place and load the games
  after it. The login dialog no longer says its credentials are for changing
  settings.
  - The WebDAV share's game files asked for a login only when the User-Agent
    named a WebDAV client. The client sets that header, so a browser or `curl`
    downloaded any game without one; every download of a game now requires it.
  - The live game and its coach commentary are still readable without a login,
    as the live board page shows them.
- **The web app is no longer reachable around nginx**: Flask listened on
  `0.0.0.0:5000`, so anyone on the network reached it at `http://<board>:5000`.
  There the whole app was served over plain HTTP, including the login dialog,
  so the board's Linux password crossed the network unencrypted. The password
  change refuses plain HTTP by reading the scheme nginx forwards, and there a
  client could send that header itself. Flask now listens only on 127.0.0.1,
  where nginx forwards to it, and so does `scripts/run-web.sh`.
- **The browser no longer keeps the board's password**: the web app stored the
  Linux account's username and password, base64-encoded, in `localStorage` (or
  `sessionStorage` without "Remember me") and sent them as HTTP Basic on every
  request. Any script running in the page could read them, and the account has
  passwordless sudo, so one script injection gave root on the board. The login
  dialog now sends the password once to `POST /api/auth/login`, which checks it
  against the account and answers with a random session token in an `HttpOnly`,
  `Secure`, `SameSite=Strict` cookie that page scripts cannot read. "Remember
  me" keeps the session for 30 days; otherwise it ends with the browser, and
  the board ends it after 12 hours. The board stores only SHA-256 digests of
  the tokens, in a file only its owner can read.
  - The API accepts only the session cookie. HTTP Basic is accepted only on the
    WebDAV share, whose clients have no login page.
  - The credentials an earlier version stored are erased when the web app
    loads.
  - A write request whose `Origin` names a host other than the board is
    refused, so another site cannot make the browser send a signed-in change.
  - The password change checks the typed current password against the account
    and ends the account's other sessions; the browser that made the change
    stays signed in. A password changed outside the web app does not end
    sessions; they last until they expire or their browser logs out.
  - The login dialog reports a wrong password when it is submitted instead of
    on the next request, and shows a Log out button when the browser is signed
    in.
- **Engine option probing is cached**: an unauthenticated request could start an
  engine process per call. Results are cached per engine binary and shared
  between concurrent callers, and the cache is cleared when an engine is
  installed.
- **Removed the WebDAV path that made arbitrary files world-writable**: a request
  could set mode 0777 on any path listed in a file at the share root.
- **The Centaur serial dev proxy no longer leaves the UART world-writable**: it
  ran `chmod 666` on the real `/dev/ttyS0` and on its own PTY, and never put the
  device's mode back, so after the proxy exited any local user could read and
  write the board's serial line until the next reboot. The proxy now gives the
  device to its own user with mode 600 while it runs and restores the original
  owner, group and mode on exit. The PTY keeps the mode it is created with,
  since it already belongs to the user that runs both the proxy and `centaur`.
- **Original Centaur's translate mode no longer leaves the board UART
  world-writable**: the serial tap ran `chmod 666` on the parked
  `/dev/ttyS0.real` and on its PTY, and `mv` keeps a node's mode, so after
  returning to Universal Chess any local user could read and write the
  board's serial line until the next reboot. The tap no longer changes either
  mode, and `uc-centaur-serial-admin` no longer accepts `chmod`. The service
  user already opens the UART outside translate mode, and Centaur runs as that
  user, which owns the PTY. A board that has used translate mode since its
  last boot keeps mode 666 on `/dev/ttyS0` until it reboots.
- **Uploaded and downloaded custom engines are executable by their owner
  only**: they were installed with mode 0755, so every local account could read
  and run them. Both services that launch engines run as the account that
  installs them, and root launches them through the owner bit, so they are now
  installed with mode 0700. Engines installed before this change keep their mode
  until they are installed again.
- **Password handling hardened**: WebDAV password hashes are compared in constant
  time, and the minimum password length is raised from 4 to 6.
- **The web login no longer accepts any password when the web service runs as
  root**: the login tried PAM, then the stored hash, then ``su``. Each one ran
  when the one before it refused, so ``su`` ran on every failed login for up
  to two seconds. ``su`` started by root asks for no password. So with the web
  service's user changed to root and no ``crypt`` module, which Python 3.13
  removed, a wrong password fell through to ``su`` and signed in to any
  account with a password set. Now the first backend able to judge the account
  decides:
  - PAM decides as root, and for the service's own account, the only one
    ``pam_unix`` can check for a caller that is not root.
  - A readable stored hash decides when ``crypt`` is available.
  - ``su`` is asked only when neither can decide, and never as root.

  A wrong password for the service account no longer starts ``su`` at all.
- **A signed-in web page no longer starts a password check on every
  request**: the web app sends the password with each request, and each one
  was checked from scratch. For an account other than the one the service runs
  as, that started ``su``. For the service's own account, PAM started its
  ``unix_chkpwd`` helper. A successful check is now remembered for 60 seconds
  per account, so the requests of a signed-in page are checked once per 60
  seconds instead of once each. Requests that arrive together before the first
  check finishes are each still checked. The window has these limits:
  - Only successes are remembered. Every wrong password still reaches the full
    check.
  - The remembered value is an HMAC-SHA256 of the password under a key
    generated each time the service starts, not the password itself.
  - The account is still looked up on every request, so a deleted account is
    refused at once.
  - Changing the password through the web app forgets the old one at once,
    including a check of it that was still running.
  - A password changed or an account locked by other means, such as ``passwd``
    over SSH, keeps signing in to the web app until its 60 seconds end.
- **Changing the web password requires the current one**: the change-password
  form's current password was required but never compared, so a browser
  holding stored credentials could set a new password without knowing the old
  one. It must now equal the password the request signed in with, compared in
  constant time; a mismatch is 400 "Current password is incorrect". A password
  field that is not a JSON string is now refused with 400. A list used to pass
  the checks and set its printed form, ``['...']``, as the password.
- **A WebDAV refusal no longer invites cross-origin requests**: the 401 sent
  ``Access-Control-Allow-Origin: *`` with the allowed methods and headers,
  although no successful response carries CORS headers and the web app is
  served from the same origin. The 401 now carries only ``WWW-Authenticate``.
- **Supply chain**: all GitHub Actions are pinned to immutable commit SHAs rather
  than mutable tags, and advisories in the web-app development lockfile are
  resolved (`js-yaml` 4.3.2, `sharp` 0.35.5, `browserslist` 4.28.9, `undici`
  7.30.1, `source-map-js` 1.2.2, `brace-expansion` 1.1.21 and 5.0.12, `nanoid`
  3.3.20, plus `vitest` / `@vitest/mocker` 4.1.11 and
  `baseline-browser-mapping` 2.11.21). Those packages are test and build tools;
  they are not in the bundle the board serves.
- **The security scanners pass across the whole tree, not only on changed
  files**: CI blocks on ruff's security rules, bandit and semgrep only for the
  files a push touches, so 31 ruff, 27 bandit and 3 semgrep findings sat in
  files nobody had edited (the `analyze.sh` usage text also claimed semgrep
  always scanned the whole tree, which it did not). Each was resolved on its
  merits. The Centaur display shim refuses a socket path too long for
  `sun_path` instead of truncating it to one that names a different socket. The
  Millennium simulator stops `rfcomm` through argument lists instead of
  `os.system` shell strings. The relay's port probe no longer re-closes the
  previous port's socket, behind a bare `except`, when creating a socket fails.
  Cleanup that discarded every exception now suppresses only the error the call
  can raise, or logs it at debug level. The remaining fixed-argument subprocess
  calls carry their justification on the line.
  - The whole-tree scan also covers `tools/` now. The changed-files gate
    already scanned any `.py` file a push touched there, so a clean whole-tree
    run did not mean an edited tool would pass. Among its findings, the
    Millennium BLE proxy firmware copied its scan-name filter onto itself on
    every rescan, an overlapping `strncpy`, which is undefined behaviour.

### Notes

- Python version: 3.13 (Debian Trixie); the SD-card setup tool needs 3.9
- Requires Raspberry Pi with DGT Centaur board

---

## [1.3.3] - Previous Release (DGTCentaurMods)

See the [DGTCentaurMods repository](https://github.com/EdNekebno/DGTCentaurMods)
for historical release notes.

