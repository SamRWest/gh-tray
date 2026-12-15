# gh-tray

For when you can't keep track of all your pull requests.

A system tray app that watches your GitHub pull requests, lists what changed, sends a desktop notification when
something needs you, and opens the pull request or a terminal dashboard ([gh-dash](https://github.com/dlvhdr/gh-dash)).
Works on Windows, macOS and Linux.

![The changes window, listing what wants attention](docs/popup.png)

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and [git](https://git-scm.com/). Run it straight
from GitHub, with nothing installed:

```bash
uvx --refresh --from git+https://github.com/SamRWest/gh-tray gh-tray
```

Or install it as a tool, which puts `gh-tray` on your path:

```bash
uv tool install --refresh git+https://github.com/SamRWest/gh-tray
```

Remove it again with `uv tool uninstall gh-tray`.

On first start it checks for the [GitHub CLI](https://cli.github.com/) and gh-dash, and offers to install what is
missing. Sign in with `gh auth login` if you have not already; answer HTTPS to the protocol question. You can check
everything again at any time with `gh-tray setup` (with the `uvx` form above, put `setup` on the end).

gh-tray checks every account the GitHub CLI is signed in to, say a work and a personal one, whichever one
`gh auth switch` has made active. Run `gh auth login` again to add another account. Untick an account under **GitHub
accounts to check** in the settings to stop checking it.

## Use

The tray icon shows how many changes you have not seen yet. It is red when something of yours is broken or blocked,
amber for anything else unread, green when there is nothing to do, and grey when the last poll failed.

| On the icon  | Gets you                                                                                          |
| ------------ | ------------------------------------------------------------------------------------------------- |
| Hover        | A short status summary                                                                            |
| Click        | The changes window                                                                                |
| Right click  | The menu: dashboard, refresh, mark all seen, pop-ups, settings, reset window layout, log and quit |
| Middle click | The same menu, on desktops that keep the right click to themselves                                |

In the changes window:

- Double-click a row to open it on GitHub. Right-click a row to mark it seen or unseen, copy its URL, review it in an
  IDE, or remove the worktree a review made.
- Hold Ctrl or Shift and click to highlight several rows. The right-click menu then copies all their URLs, one per line.
- Click a heading to sort. Use the buttons at the bottom to filter, and Ctrl+F to search every column.
- The **Account** column names which of your GitHub accounts found each row. With two or more accounts, a list at the
  bottom shows just one account's rows. A review in an IDE clones and checks out as that account, so a private
  repository only one of your accounts can see still works.
- Closed pull requests, and ones you have already reviewed, are hidden until you press **Show closed** or **Show
  reviewed**; each sits on a tinted background so it reads as done.
- Every open pull request of yours is listed, as an **Author** row already marked seen when it wants nothing of you.
  Turn **Show all my PRs** off in the settings to list only those waiting on you.
- Hold Ctrl and scroll to change the text size. Drag the title to move the window and an edge to resize it.
- The window opens where you last moved it, at the size and column widths you last dragged. Until it is moved it opens
  beside the tray icon, sized to fit its rows. **Reset window layout** in the menu goes back to that, and to the
  standard text size.
- **Open dashboard** opens gh-dash in a terminal. **Menu** opens the tray menu, for desktops that offer no other way.
- The window has rounded corners and a see-through background where the desktop can draw them, blurred behind on Windows
  11, macOS and KDE. The blur switch and opacity slider in the settings show their effect as you move them.

You are notified when a review is requested of you, your checks break, a reviewer asks for changes, someone mentions
you, or a pull request of yours becomes ready to merge. New comments and merge conflicts are listed but not announced
unless you turn them on. Only changes are reported, never standing state, so an old backlog does not become a wall of
notifications. Untick **Pop-up notifications** in the menu to stop the pop-ups altogether, say for a meeting; changes
are still listed and counted, and ticking it again brings back the kinds chosen in the settings.

### Reviewing in an IDE

**Review in VS Code**, named after your default IDE, opens a pull request in its own worktree, so your clone's branch
and uncommitted work stay as they are. **Review in other IDE** offers the rest of VS Code, PyCharm, IntelliJ IDEA and
WebStorm. Two settings shape it:

- **IDE command** is the default IDE, VS Code unless you change it. Pick a ready-made command, such as
  `pycharm64 {folder}` on Windows, or type your own; `{folder}` stands for the worktree, and goes on the end if you
  leave it out.
- **Checkout folder** is where clones go, with worktrees in a `gh-tray-worktrees` folder inside it. It starts as your
  system's temporary folder.

The tray looks in the checkout folder for a clone with a remote for the pull request's repository, and clones it there
over HTTPS if there is none, so git signs in as the account that found the pull request rather than your SSH key's. It
adds a worktree named like `gh-tray-worktrees/widget-pr7` and checks the pull request out in it with `gh pr checkout`,
on a branch of the same name. Keeping worktrees in their own folder means a worktree of your own beside the clones, even
one named `widget-pr7`, is never mistaken for one of the tray's. A later review of the same pull request brings its
worktree up to date instead, wherever that worktree is. The **WTree** column ticks each pull request that has a
worktree. If the IDE command or checkout folder has been cleared, the settings open at the one missing, and the review
carries on once you save.

A small window shows each step while it runs. Each git or GitHub step gets 60 seconds; a clone cut short is cleared
away, and a repository too big to clone in that time can be cloned into the checkout folder by hand. If the IDE command
fails because its launcher, such as `idea64`, is not on your PATH, the message says so: add the launcher's folder to
PATH, or give its full path in the settings.

**Open worktree dir** shows a pull request's worktree in your file browser. **Remove local worktree** deletes it once
you are done; both are greyed out until there is one. **Remove all local worktrees** does the same for every review
worktree in `gh-tray-worktrees`: a folder named like `widget-pr7` on the branch of that name, so nothing else there is
touched. Git refuses to remove a worktree holding uncommitted work, though an IDE's `.idea` folder does not count, and
the pull request's branch stays in the clone. A worktree an IDE or other program has open is left alone, with a message
to close it first, since deleting it would leave the IDE looking at half a repository. Should git still fail part way,
the worktree is put back as it was.

No IDE can be told to open one pull request, so the tray opens the folder and lets the IDE find it:

- VS Code's
  [GitHub Pull Requests](https://marketplace.visualstudio.com/items?itemName=GitHub.vscode-pull-request-github)
  extension looks up the pull request for the checked-out branch when the folder opens, and shows its review comments in
  the editor.
- JetBrains IDEs do the same only once their **Pull Requests** tool window has been opened in that project. Open it from
  **Git | GitHub | View Pull Requests**, and the review comments appear in the editor.
- A pull request from a fork may not be recognised either way; open it from the IDE's own pull request list instead.

## If something goes wrong

**Open log** in the menu shows the log. To watch the tray in a terminal instead, run `gh-tray --foreground`, or add
`--verbose` for every detail. Settings and history live in your platform's application data folder:
`%LOCALAPPDATA%\gh-tray` on Windows, `~/.local/share/gh-tray` on Linux, and `~/Library/Application Support/gh-tray` on
macOS.

On Linux the toolkit also needs the `libxcb-cursor0` package (or your distribution's equivalent); `gh-tray setup` names
the command to install it.

## Developing

Clone the repository and run `uv run poe init` to install the dependencies and pre-commit hooks. `uv run poe` lists the
jobs: tests, type checks, lint, and running the tray from source.
