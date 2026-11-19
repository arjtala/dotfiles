# Local and SSH tmux colors

The status label identifies each attached client: LOCAL uses the green shared
palette, while SSH uses a gray status bar. The helper reads SSH_CONNECTION from
each client's process environment, rather than the server/session environment,
which can be stale when local and SSH clients share a server.

Pane backgrounds require literal window options: local windows use the palette
background (currently #1b2a1e), and SSH windows use #32302f. A window viewed from
both kinds of client uses the SSH background because window options are shared;
its status label remains specific to each client.

The helper runs in the background on attach, detach, focus, session changes and
window creation. Cached identities/styles avoid repeated writes. Status formats
run no shell commands, refresh every 15 seconds, and use a minute-resolution clock.
The theme picker overrides the pane background for the invoking session,
including SSH windows. Enter keeps the choice for the session, Escape restores
the previous choice, and `tmux-theme-preview reset` clears the override. The
status bar still identifies SSH clients. Linked windows share one style. If
both sessions choose an override, the first session ID takes precedence.

During the 2026-10-23 stall investigation, tmux command responses stayed below
5 ms across 120 samples; no timeouts or host CPU/memory pressure were observed.
The user reported no recurrence after the changes. This does not establish the
original freeze's cause. No server restart or pane termination was required.

On 2026-11-13, the 3.7c server stopped answering commands while a debugger
backtrace showed `grid_get_cell -> tty_draw_line -> screen_redraw_screen`.
This matches upstream issue https://github.com/tmux/tmux/issues/5664: a narrower
client can trigger unsigned width underflow when drawing pane border titles.
The main config disables `pane-border-status` on 3.7 as a workaround; 3.8 and
other versions retain the titles. Disabling titles does not change cached labels.
After applying the workaround live, all five panes remained running and 20 of
20 command probes succeeded in 1.1–2.1 ms. The saved config passed `source-file -n`.
