# Web interface

RattleForge renders its interface on the server. It does not load fonts, icons,
or scripts from another service. The browser's secure display cookie selects
English or Russian and light, dark or system appearance independently of the
signed-in session. Changing these preferences never grants access. System
appearance follows the operating system. User-provided content is not translated.

## Navigate and edit

- On desktop, hover over the icons on the left or use **Tab** to reveal the
  section names. The content slides aside as the menu expands and returns
  when the pointer and focus leave. Following a sidebar link keeps it open
  through the next page load in that tab. Touch screens keep the labels visible.
  On narrow screens, scroll the navigation row sideways to reach more sections.
- Select an owner in the top breadcrumb or directory to open their profile. Your
  name at the right opens your own profile. A profile link is not a permission grant.
- Use Ctrl/⌘ K to search projects, issues and pull requests. The star pins a project in your directory.
- Open **Settings** in the account sidebar to manage your profile, SSH keys, your HTTPS token,
  your password, language and theme. The MCP token tab appears only if the
  administrator configured MCP. Repository settings stay on the repository sidebar.
- Select a branch from the disclosure beside the file/history buttons. This
  preserves the selected path. If that path does not exist on the new branch, use
  Files to return to the root. Select a directory in the breadcrumb to move up.
- The branching arrow creates a branch and the tag icon creates a tag.
  Opening one menu closes the other. Press Escape to return to its icon.
  The connected dots open the commit graph.
- To delete a branch, open the branch picker, select its trash icon, check the
  commit and type the exact branch name. A writer can delete an unmerged
  branch. Keep a copy of any commits you need. The server refuses to delete
  the default branch, a protected branch, the last branch or a changed tip.
- The Files, History and Edit icons have accessible names and hover/focus labels.
  Touch layouts add visible labels; standard choice fields keep keyboard and
  native picker semantics. The hand-drawn file glyphs indicate types visually;
  the actual file name remains the link text.
- Writers can add a file on a populated branch or change its path to rename
  or move it. **Delete file** removes the file at the original path. Use
  **Preview diff** to inspect edits. For large changes it shows the entire
  changed block. Tab inserts spaces, Shift+Tab leaves the editor.
  Enter a new branch name to create a branch and PR together. Choose **Commit changes…** to
  enter a message, then confirm. Escape returns to the editor with your draft.
  Without JavaScript the message field expands inline. The local script colors
  common source and configuration files up to 256 Ki characters, including
  YAML workflow expressions. This is lexical highlighting, not validation.
  The editor binds the write to the displayed branch and commit;
  concurrent changes return a conflict rather than overwriting them. Large
  files, mixed line endings, links, submodules and binary files are not editable
  here. Use your Git client for those.
- Press **T** on a tree or file page. Search returns at most 200 matching paths
  or literal code hits. Code links target numbered lines. Git output is capped
  at 1 MiB. The graph shows the latest 150 commits across branches and tags.
- Raw returns plain UTF-8 text or a binary download. Copy uses the browser
  clipboard on HTTPS. PNG, GIF, JPEG and WebP files up to 1 MiB display inline.
  Markdown up to 128 KiB uses a local copy of markdown-it 14.1.1 with embedded
  HTML and image loading disabled. A basic README view works without scripts.

## Branches and releases

An owner can protect existing branches. RattleForge manages Git's local
receive.hideRefs entries to block direct pushes through both transports.
Leave these entries under application control. Configure protection while
no receive operation is in flight. Existing web edits must use a new branch.
Protected PRs require the latest Actions run on the exact source branch and
commit to have succeeded. This does not certify a particular workflow or runner.
Check the [reviewed tips and merge method](history.md) before merging.
The repository settings tabs group access, branch protection, [Actions](actions.md), runners and inputs.

Choose **+** next to **Releases** to publish. The separate Tags view also includes tags without a release.

Writers can create a lightweight tag and release from the selected branch tip.
An optional attachment is limited to 48 KiB, with an ASCII filename starting
with a letter or digit and containing letters, digits, dot, underscore or hyphen.
Back up both the Git directory and SQLite. A database failure after tag creation
may leave a tag without release notes. The release preserves its original
commit ID even if a Git client subsequently moves the tag.

## Profiles and contributions

Click the owner in a repository breadcrumb, or your name in the header.
Choose **Settings → Profile** for your display name, bio and a local PNG or JPEG up to 48 KiB.
A profile lists only repositories the visitor can already see. A private year
calendar counts newly delivered commits by SSH or HTTPS push day in UTC. The authenticated sender gets credit, even when the author differs. Shared history
within a repository counts once. Older unrecorded pushes cannot be reconstructed
from the author's address. The legacy /activity report remains separate.

Notifications lists up to 100 recent mentions and replies to your issues
and PRs, subject to current repository permissions. The inbox and active job
pages refresh every 15 seconds when visible and idle. Event recording begins
when this version is installed.

## Manage work and accounts

Writers can edit issues, add comments and move cards. **Edit issue** sits
beside the stage controls. The switch at the top right changes between the list and the board.
Owners configure stages and event rules in **Settings → Issues and board**. The
[builder and YAML view](boards.md) edit the same configuration. To delete an issue, select the trash icon next to its title, enter the
issue number and choose **Delete permanently**. Reference
a file as `[[path/to/file]]` in the description or a comment. Links stay in the
current repository; HTML in user text is never interpreted as application markup.

Repository owners manage explicit memberships under **Settings → Members**. Enter an
existing account's username to add it as a reader or writer, change an
existing member's role, or explicitly confirm revocation on their card.
The owner is implicit and cannot be changed here; no administrator role is
granted by a repository. The existing one-use invitation workflow remains
available. Internal repositories are still readable by all signed-in
accounts; revocation removes the explicit membership, not that shared read
access. In-flight operations may finish. Outstanding unused invitation links
remain valid until their normal expiration or redemption.

Password changes require the current password and revoke all browser sessions and the MCP token.
Git tokens and SSH keys remain independently revocable. Repository removal is an
owner-only operation, confirmed with the full owner/name and bound to the
specific numeric repository ID. Project mutation forms also carry the
repository generation shown on the original page: refresh after upgrading or
if a conflict indicates that the repository was removed or recreated. Member,
pull request, runner, job and input forms use an explicit generation-bound
POST target; Git clients and ordinary browsing URLs are unchanged. The editor
also binds its write to that generation in addition to the displayed commit.

The Git data normally moves to
`RF_DATA/repos/<id>.git.deleted`. This is a retained Git archive, not a backup
of deleted issues, pull requests, settings or jobs. Already running jobs or
Git transports are not forcibly terminated. Keep independent backups.

## Design references

The interface follows [Apple's button guidance](https://developer.apple.com/design/human-interface-guidelines/buttons)
and [GitLab Pajamas buttons](https://design.gitlab.com/components/button/):
consistent control sizes, concise action labels, keyboard-visible focus and
semantic links for navigation. The tab icon uses the three stripes of the RattleForge mark.

Press T to search the current branch inline. Use the branch or tag icon to
create a ref at the displayed commit. A moved source or existing destination
fails without replacing a ref. The graph shows up to 150 commits across branches
and tags. Markdown files up to 128 KiB open rendered, with a source toggle.
Line links open the source directly.

Issue replies quote the original text. Writers can delete their own comments,
and the repository owner can moderate all comments. Existing quotes are independent
text. Use [[src/main.rt]] to link a path on the default branch.
