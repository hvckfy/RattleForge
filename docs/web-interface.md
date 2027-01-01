# Web interface

RattleForge renders pages on the server and serves its own fonts, icons and
scripts. Choose English or Russian and a light, dark or system theme under
**Settings → Language and theme**. Select **RU** or **EN**, choose **Auto**,
**Light** or **Dark** and press **Save**. Use the arrow keys to change an
option while its group has keyboard focus. The browser stores these preferences in a
secure display cookie independent of your session. User content and custom
board labels stay in their original language.

## Navigation and settings

Select the **RattleForge** logo to return to the repository directory. The
star pins a project there. Use the magnifying glass in the header or press
**Ctrl+K** or **⌘K** to search across visible repository names, descriptions,
issue titles and pull request titles. Search returns up to 50 matches.

On desktop, hover over the left sidebar or use **Tab** to reveal the labels.
The content slides aside. Following a sidebar link keeps the menu open across
the page load in that tab. Move the pointer and keyboard focus away to collapse
it. Touch screens keep labels visible. On narrow screens, scroll the navigation
row sideways.

Select your username in the header to open your profile. The **account
sidebar** includes **Settings** for **Profile**, **SSH keys**, **HTTPS tokens**,
**Password** and **Language and theme**. **MCP token** appears when the server
has [MCP](mcp.md) configured. **My runners** stays in the account sidebar.
Administrators also see **Server runners** and **Users**.

The **repository sidebar** contains **Code**, **Commits**, **Releases**,
**Issues**, **Pull requests** and **Actions**. Owners also see **Settings**.
Its tabs are **General**, **Issues and board**, **Members**,
**Branch protection**, **Actions**, **Runners** and **Variables and secrets**.
Edit the project description under **General**. Use **Actions** in the
sidebar for runs and pipeline rules. Use **Settings → Actions** for skipped
run explanations and API or webhook tokens. See [Actions and benchmarks](actions.md).

## Git access

Use **+** beside the input to submit. Hover over an icon for its label.
Keyboard users can press Tab to focus a control, then Enter to activate it.

- In **Settings → SSH keys**, paste the complete `ssh-ed25519` public key
  in the top field, enter a device name below it and press **+**. The table shows
  the saved name and public key. An optional trailing SSH comment is discarded.
  Never paste a private key.
- In **Settings → HTTPS tokens**, type a name and press **+**. Copy the
  generated value immediately. Use your account name and that token as the
  Git HTTPS password. Returning to the page shows only token names.
- Names are trimmed and support 1–64 characters. Use a distinct name per device.
  Creating a second credential leaves the first in place. To retire one,
  select its row's trash icon and confirm. Cancel or press Escape to keep it.
  If a token is lost, create a replacement and revoke the old row.
  **MCP token** remains a separate, single active credential with its own lifetime.

## Profiles and contributions

Select an owner in the directory or repository breadcrumb to open their
profile. **Settings → Profile** lets you change your display name and bio,
upload a local PNG or JPEG up to 48 KiB, or reset the avatar to an initial.
The profile shows your name, bio and repositories directly on the page.
Visitors see only the repositories you own that they can already access.

Your own profile also shows a private year calendar above the repository
list. Hover over a day for its date and count. The calendar credits the
account that pushed each new commit over SSH or HTTPS on the UTC day of
delivery. The author email and commit date do not affect the count. Pushing
the same commit to the same project again, even over the other transport,
adds no credit. The total includes only projects you can still access.

The server records activity after Git accepts a push. If recording fails,
the push still succeeds and the calendar may undercount it. A new
installation cannot reconstruct earlier pushes from Git author data.
The separate `/activity` report lets you query by author email without
changing your calendar.

**Notifications** shows up to 100 recent mentions and replies to your issues
and pull requests, subject to current project permissions. The inbox
refreshes when the newest visible notification changes.

## Live updates

The inbox and active job logs use server-sent events (SSE) in browsers with
`EventSource`. The server rechecks the signed-in user and applicable project
permissions while streaming. The inbox waits for a visible page with no
focused control or selected text before refreshing. A job page loads the
existing output first, then follows the latest active attempt. It keeps a
bounded tail on screen. Use [log paging](automation.md#calling-the-api) for
the full stored output.

| Browser GET | Cursor and data |
| --- | --- |
| `/notifications/events?offset=N` | `inbox.N` identifies the latest visible notification. A change sends `refresh`. |
| `/<owner>/<project>/actions/<number>/events?attempt=A&offset=B` | `<number>.A.B` tracks the next UTF-8 byte offset in that attempt. Data is a JSON string containing the new output. |

Reconnects use `Last-Event-ID` in preference to the initial query offset.
A quiet stream sends `ping` roughly every 12 seconds. The log sends `done`
at completion or `fallback` if a chunk cannot fit an event. Browsers without
SSE or with a permanent stream failure check the inbox every 15 seconds
and active logs about every 2.5 seconds after catching up.

The two feeds share 12 subscription slots. Each subscription queues at
most four events of up to 16 KiB each, with a 35-second idle limit and
a 30-minute lifetime. Disable response buffering at the
[reverse proxy](../deploy/server/README.md#limits-and-reverse-proxy).

With Playwright Core and Chromium installed, run
`node --test tests/live_ui.test.cjs` to check byte offsets, reconnects,
attempt switches and inbox refreshes offline.

## Browse and edit code

- Open **Code**. The download arrow beside the repository name opens **Clone**
  with both SSH and HTTPS addresses. Add an Ed25519 public key in account
  **Settings → SSH keys**, or use your username and the Git token from
  **Settings → HTTPS tokens** for HTTPS.
- Pick a branch beside **Files** and **History**. Switching branches keeps the
  current path. If it is missing, choose **Files** to return to the root.
  Select any directory in the breadcrumb to move up.
- Press **T** to focus **Find file**. The magnifying glass inside the field
  switches to **Search code**. The inline list shows up to 20 suggestions.
  Use the arrow keys to select a result and Enter to open it. The full
  search response is limited to 200 paths or literal code matches within
  the 1 MiB Git output limit. Code results link to lines.
- Select the latest commit above the tree to see its patch. **History** beside
  the branch picker lists commits on that branch. **History** in the file
  toolbar lists changes to that file. **Blame** shows who last changed each
  line. See [Code history and review](history.md) for the graph, comparisons,
  snapshots and line links.
- **Raw** returns plain UTF-8 text or a binary download. **Copy** uses the
  browser clipboard on HTTPS. PNG, GIF, JPEG and WebP files up to 1 MiB
  display inline. Markdown up to 128 KiB opens in **Preview** with a **Source**
  switch. Line links open the source. Rendering uses a local copy of
  markdown-it 14.1.1 with embedded HTML and image loading disabled.
  A basic README view works without scripts.

Writers can create or edit regular UTF-8 files up to 32 KiB on a populated
branch. Change **File path** to move or rename a file. **Delete file** removes
the original path. Use a Git client for mixed line endings, links, submodules,
binary files or larger edits.

Use **Preview diff** to inspect the draft. Large changes show the entire
changed block. Tab inserts spaces and Shift+Tab leaves the editor. The local
script highlights common source and configuration files up to 256 Ki
characters, including YAML workflow expressions. It does not validate them.

Choose **Commit changes…**, enter a message and confirm. Enter a new branch
name in the same dialog to open a pull request. Protected branches require
this option. Escape returns to the editor with the draft. Without JavaScript,
the message field expands inline. If the branch tip has moved, the server
rejects the edit to preserve the newer change.

## Branches and releases

In **Code**, select the branching arrow or tag icon, check the source commit,
enter a name and choose **+**. Opening one menu closes the other. Escape
returns focus to its icon. A moved source branch or an existing destination
prevents creation.

To delete a branch, select its trash icon in the picker, check the commit
and type the exact branch name. Writers can delete unmerged branches.
Keep a copy of commits you need. The server refuses to delete the default
branch, a protected branch, the last branch or a changed tip.

Owners can protect existing branches under **Settings → Branch protection**.
RattleForge manages Git's local `receive.hideRefs` entries to block direct
pushes over both transports. Leave these entries under application control
and configure protection while no receive operation is in flight.
See [protected branch checks](history.md#review-a-moving-branch).

**Releases** has separate tabs for release notes and tags. **Tags** includes
tags without release notes. Writers can choose **+** beside the title once
the repository has a branch. Create a tag at the selected branch tip or
select an existing tag. Start a draft, add [multiple attachments](ci-files.md)
and publish it as a release, prerelease or latest. The legacy form without
JavaScript keeps its single 48 KiB inline attachment.

Back up the Git directory, SQLite and the blobs directory together. A database failure after tag
creation may leave a tag without release notes. The release preserves the
original commit ID even if a Git client subsequently moves the tag.

## Issues and board

Open **Issues** and use the switch at the top right to change between
**List** and **Board**. Writers can edit issues, add comments and move
cards. **Edit issue** sits beside the stage controls. **Links & labels**
lets you assign a person, add labels and link a branch or pull request.
Owners configure stages and event rules in **Settings → Issues and board**.
The [builder and YAML view](boards.md) edit the same configuration.

Use `[[src/main.rt]]` in a description or comment to link to a file on the
default branch. **Reply** inserts a mention and a quoted excerpt. Writers
can delete their own comments. The owner can moderate all comments.
Existing quotes remain independent text. To delete an issue, the owner
selects the trash icon next to its title, enters the issue number and
chooses **Delete permanently**.

## Access and removal

Repository owners manage explicit memberships under **Settings → Members**.
Enter an existing username to grant read or write access, change a member's
role or confirm revocation on their card. The owner is implicit. Membership
cannot grant server administrator access. One-use invitations remain
available. All signed-in users can read internal repositories even after
explicit membership ends. In-flight operations may finish. Unused invitation
links remain valid until expiration or redemption.

Password changes require the current password and revoke all browser sessions
and the MCP token. Git tokens and SSH keys remain independently revocable.

Only the owner can remove a project under **Settings → General**. Type the
full `owner/name` to confirm. Project forms carry the numeric repository ID.
Refresh after upgrading or if a conflict indicates that the repository was
removed and recreated. This also applies to member, pull request, runner,
job and variable forms. Git clients and browsing URLs stay unchanged.

The server normally moves the Git data to `RF_DATA/repos/<id>.git.deleted`.
That archive excludes deleted issues, pull requests, settings and jobs.
Running jobs and Git transports may finish. Keep independent backups.

## Design references

The interface follows [Apple's button guidance](https://developer.apple.com/design/human-interface-guidelines/buttons)
and [GitLab Pajamas buttons](https://design.gitlab.com/components/button/)
for consistent control sizes, concise labels and keyboard-visible focus.
The browser tab uses the three stripes of the RattleForge mark.
