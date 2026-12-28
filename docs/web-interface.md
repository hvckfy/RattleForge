# Web interface

RattleForge renders its interface on the server. It does not load fonts, icons,
or scripts from another service. The browser's secure display cookie selects
English or Russian and light, dark or system appearance independently of the
signed-in session. Changing these preferences never grants access. System
appearance follows the operating system. User-provided content is not translated.

## Navigate and edit

- Select an owner in the top breadcrumb or directory to open their profile. Your
  name at the right opens your own profile. A profile link is not a permission grant.
- Select a branch from the disclosure beside the file/history buttons. This
  preserves the selected path. If that path does not exist on the new branch, use
  Files to return to the root. Select a directory in the breadcrumb to move up.
- The Files, History and Edit icons have accessible names and hover/focus labels.
  Touch layouts add visible labels; standard choice fields keep keyboard and
  native picker semantics. The hand-drawn file glyphs indicate types visually;
  the actual file name remains the link text.
- A writer can edit an **existing regular text file only**. Choose **Commit changes…** to
  enter a message, then confirm. Escape returns to the editor with your draft.
  Without JavaScript the message field expands inline. The local script colors
  common source and configuration files up to 256 Ki characters, including
  YAML workflow expressions. This is lexical highlighting, not validation.
  The editor binds the write to the displayed branch and commit;
  concurrent changes return a conflict rather than overwriting them. Large
  files, mixed line endings, links, submodules and binary files are not editable
  here. Use your Git client for those, and for creating or renaming paths.

## Profiles and contributions

Click the owner in a repository breadcrumb, or your name in the header.
A profile lists only repositories the visitor can already see. The rectangular
12-week calendar counts commits matching a configured Git author email, not
verified authorship. Refresh the snapshot on your own profile. This is explicit:
opening somebody's profile does not walk their Git history. Sharing totals is
opt-in; the email itself is not public. The visible counts exclude repositories
that either person cannot access and label a partial snapshot instead of
presenting incomplete results as a full count.

## Manage work and accounts

Writers can edit issues, add comments and move cards. Owners can configure
the three column labels/order and delete an issue with confirmation. Reference
a file as `[[path/to/file]]` in the description or a comment. Links stay in the
current repository; HTML in user text is never interpreted as application markup.

Repository owners manage explicit memberships under **Members**. Enter an
existing account's username to add it as a reader or writer, change an
existing member's role, or explicitly confirm revocation on their card.
The owner is implicit and cannot be changed here; no administrator role is
granted by a repository. The existing one-use invitation workflow remains
available. Internal repositories are still readable by all signed-in
accounts; revocation removes the explicit membership, not that shared read
access. In-flight operations may finish. Outstanding unused invitation links
remain valid until their normal expiration or redemption.

Password changes require the current password and revoke all browser sessions.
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
semantic links for navigation. The site icon is the original
[Rattle-Fang favicon](https://github.com/hvckfy/Rattle-Fang/blob/dce855a079850ae300f01f4e996a20fa1ece9ce4/site/public/favicon.svg)
under [Apache License 2.0](licenses/rattle-fang-favicon-Apache-2.0.txt).
