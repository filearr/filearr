# Tray icon for Windows agents (design 2026-12-31, option A)

**Why:** the agent is an invisible Windows service. Someone at the PC should see whether it is scanning
and when it last reached the server, and get to its settings without searching a log for a sign-in link.

**Who:** the people at the PC. Everyone signed in may look; only Windows administrators may change
things, unless a policy opens that to everyone.

**Goals:** status at a glance; scan now / pause / inventory from the menu; one click to the local page,
already signed in; every change decided by the same rules as the local page.

**Not goals:** a second settings window, pop-up notifications, file search in the menu, Linux and macOS,
starting or stopping the service.

**It has failed if** it lets someone do more than the policies allow, gets in the way of an update or
uninstall, or stops the agent from working when the tray itself has a problem.

## Approaches

- **A. Tray icon plus the existing local page (chosen by the owner).** One place for settings.
- **B. Native settings window.** Every setting built and maintained twice.
- **C. The local page in its own window (WebView2).** An extra dependency for little gain.

## What the person sees

```
Filearr on MYPC
● Connected, last check-in 2 min ago
  Scanning D:\media, 12,480 files so far
  Next scan: today 22:00
  -------------
  Scan now
  Pause scanning
  Run inventory now
  -------------
  Open settings...
  View logs...
  -------------
  Hide until next sign-in
```

- **Last check-in** is the newest successful contact on any of the agent's channels to the server. After
  a failure the line gives the reason in plain words: server not reachable, busy, in maintenance, or
  refusing this agent. When one channel works and another keeps failing, it says what is stuck, for
  example "Connected, but file changes are not being sent".
- **Scan line:** folder and file count while scanning. Otherwise when the last scan ended and how, or
  "Never scanned". A scan started by hand on the command line counts too.
- **Next scan:** from the schedule the agent really uses. "No schedule" when there is none.
- **Pause scanning** becomes **Resume scanning**. As on the page, a pause holds back the next scans and
  lets a running one finish; meanwhile the line reads "Paused, current scan is finishing" and the icon
  stays on scanning. When the server suspended the agent, the line says so and there is no resume.
- An item that is not allowed is greyed out with the reason in its text: "managed by server",
  "administrators only", or "local page is turned off".
- **Open settings** and **View logs** open the local page on Controls or Logs in the default browser.
- **Icon:** four states that differ in shape, not only colour: normal, scanning, paused, attention.
  Attention means one of the channels (settings, commands, file changes) failed three times in a row, or
  the service does not answer. It wins over the other states. A long check-in
  interval alone is not a fault. The tooltip repeats the first two lines.
- The status refreshes every 10 seconds, and at once after an action. The result of an action shows in
  the status line.

## Permissions

| Person | Status | Actions and page |
| --- | --- | --- |
| Windows administrator | yes | what the policies allow |
| Other signed-in user | yes | no; with `local_control_all_users` on, as an administrator |
| Someone over the network | no | no |

- Actions need the existing `local_scan_control`; Open settings and View logs need `web_ui_enabled`.
  Schedule, folders and share mappings are changed on the page, under their existing policies.
- Menu actions work with the page turned off. They are refused once the stored policy is older than
  `offline_grace_seconds`, as the page already is.
- Two new policies in a configuration group, section *Local surface*:
  - `tray_enabled`, default **on**: show the icon.
  - `local_control_all_users`, default **off**: treat every signed-in user as an administrator here.
- An administrator is not asked for a UAC prompt. The policies already limit what can be changed.
- `auth_required: false` keeps its meaning: anyone at the PC can read the page without signing in.
  Changing anything still needs a sign-in, so the table above holds for every action.
- The status shows a folder path and counts to every signed-in user, never file names or log lines.

## How it works

**One program.** The tray is `filearr-agent.exe tray`. A second program would need its own download,
signature and update.

**The service starts it.** For each signed-in session the service starts the tray with that person's own
ordinary rights, without a console window. No autostart entry is needed. Turning `tray_enabled` off
closes it, and on starts it, within a minute. "Hide until next sign-in" is respected; a crash leads to a
restart, at most three times in ten minutes. Remote desktop and fast user switching get one tray each.

**It ends with the service.** The trays belong to a Windows job that closes with the service process,
even after a crash. Install, update and uninstall replace or remove the program file and would otherwise
find it in use. While the service restarts, the icon disappears and returns.

**They talk over a new named pipe**, separate from the pipe of `filearr query`, which stays limited to
its own user.
- Open to signed-in users of this PC, closed to the network.
- The service asks Windows who is calling. Nothing the tray says about itself counts. An administrator
  whose rights are reduced by UAC is still recognised as one.
- The tray checks that the system account owns the pipe, so another program cannot pose as the service.
- Five requests: status, pause or resume, scan now, inventory now, page link.
- The permission check moves out of the web handlers into one function that the page and the pipe share.

**Signing in to the page.** The service gives out a link with a random code that works once and for 60
seconds. The page swaps it for the session cookie it already uses. The lasting token stays in the log
and is never handed to the tray. The link leads only to the PC's own page.

A session opened from the tray ends after 8 hours, when the page restarts, or, for people let in only by
`local_control_all_users`, as soon as that policy is off. Someone removed from the administrators keeps
an open session for at most those 8 hours. Sessions opened with the lasting token work as today.

**Fixed first, separately:** the page's Logs tab must not show the lasting sign-in token. Today it is in
the log lines the tab displays, so with `auth_required: false` a reader could sign in for the controls.
The log itself keeps the line: on other systems it is the only way to sign in.

**Failure:** any problem in this part is logged and never stops scanning or contact with the server. An
agent that is not run by the Windows service manager shows no tray.

## Tests

- Rules: a table of person x policies x action, run against both the page and the pipe.
- Sign-in code: works once, expires, wrong code refused, never appears in the log.
- Sessions: end after 8 hours and when `local_control_all_users` goes off. The Logs tab shows no token.
- Menu text and icon for each state, from fixed status values, without Windows.
- On GitHub's Windows machine: pipe rights, recognising an administrator, tray closed when the service
  process is killed, update and uninstall with a tray running.
- By hand on a real PC before release: administrator and normal user, sign out and in, remote desktop,
  light and dark taskbar, update through the server.

## Left to the builder

- Tray library: `fyne.io/systray` (Apache-2.0) builds for Windows without a C compiler. Pin a release
  that has been out for some weeks.
- Exact wording, icon drawing from the existing Filearr mark, file layout.

## Size

A project: agent service, tray, local page sign-in, two policies in server and console, manual.
