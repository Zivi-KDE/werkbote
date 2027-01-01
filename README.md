# Werkbote

*[Deutsche Fassung](README.de.md)*

Werkbote ("work messenger") connects Claude on the web with Claude Code on your PC. Claude on the web puts a task into a
private GitHub repo, the mailbox. Werkbote fetches it, runs Claude Code in the matching project and puts a report back.
Claude on the web reads the report and sends a follow-up task if needed.

![Overview with one running and one waiting task](bilder/uebersicht-en.png)

There is no tunnel, no open port and no server of its own, only outgoing Git connections.

> Unofficial project, not affiliated with Anthropic.

> **Beta.** Werkbote is new and has only been used on one computer so far. Starting automatically after a reboot
> (`werkbote service on`) has not been tested yet. After a reboot, check with `werkbote` whether it is running.

## Requirements

- Linux with Python 3.11 or newer and Git. Developed and tried out on Bazzite (Fedora Atomic).
- [Claude Code](https://code.claude.com/docs) 2.1.259 or newer.
- `bwrap` and `socat` for the sandbox.
- Claude Code signed in: run `claude` once and follow the sign-in.
- [uv](https://docs.astral.sh/uv/) for the installation.
- [GitHub CLI](https://cli.github.com/), signed in with `gh auth login`. Werkbote uses this sign-in and checks with it that your
  mailbox is private. Another Git sign-in for GitHub works too, but then Werkbote can't check that.
- Git has to know your name: `git config --global user.name "Your Name"` and `git config --global user.email "you@address"`.
- A Claude on the web that can write to your private repo. Test that first with a small file.

## Installation

```
git clone https://github.com/Zivi-KDE/werkbote.git
cd werkbote
uv tool install .
```

If your terminal doesn't find `werkbote` afterwards, run `uv tool update-shell` and open a new terminal. To update later:
`git pull`, then `uv tool install --reinstall .`. If the service is on, restart it: `werkbote service off`, `werkbote service on`.

## Quick start

1. Create the mailbox, a **private** repo on GitHub: `gh repo create werkbote-post --private`. It may be empty.
2. Run `werkbote`. The first time, it starts the setup and asks for the address of the mailbox, for example
   `https://github.com/your-name/werkbote-post`.
3. Change to your project folder and run `werkbote project add`. It asks for:
   - a short name and a description. Claude on the web sees both.
   - the test commands Claude Code may run. If you give none, it can only change files.
   - `ask` or `automatic`. With `ask`, you approve every task with `werkbote yes`. That is the safe choice to start with.
   - permission to create a Git repo, if the folder isn't one yet. Add a `.gitignore` first, so that build output such as
     `__pycache__/` doesn't end up in the changes.
   - whether the project may read a tool's folder, if a command uses a program from your home folder or Homebrew.
4. Run `werkbote` and choose in the menu to start it. Leave that window open.
5. Give Claude on the web access to the mailbox repo and tell Claude on the web: "Read GUIDE_FOR_CLAUDE.md in the werkbote-post repo and work with it. My goal: …"
6. When a task is done, `werkbote take` shows the changes and takes them over into your project.

`werkbote doctor` checks that everything is ready.

## Everyday use

You only need to remember `werkbote`. It shows what is running, what is waiting for you and what is done, with a menu.

| Command | Meaning |
|---|---|
| `werkbote` | overview and menu |
| `werkbote yes [nr]` | look at a waiting task and approve it |
| `werkbote no [nr]` | reject a waiting task |
| `werkbote take [nr]` | review changes and take them over |
| `werkbote stop [nr]` | stop one task, without a number pause everything |
| `werkbote resume` | accept tasks again |
| `werkbote open [nr]` | open an ended task as a normal Claude Code session |
| `werkbote help` | these commands; all others with `werkbote help all` |

All commands also exist in German (`ja`, `nein`, `nimm`, `stopp`, `weiter`, `rein`, `hilfe`), whatever language is set.

Every task has a short number that is never reused. Without a number, Werkbote takes the only matching task or lets you
choose. `werkbote service on` starts Werkbote at login (not yet tested after a reboot).

## Several tasks at once

By default 2 in total and 1 per project. More per project: `werkbote project parallel <project> 2`. The total is
`gleichzeitig` in `~/.config/werkbote/config.toml`. Follow-ups always wait for their predecessor.

## Models and accounts

- `werkbote project model <project> sonnet` sets a fixed model, `default` removes it.
- `werkbote account add work` sets up another Claude account, for example to keep private and work apart.
  `werkbote project account <project> work` ties it to a project.
- Every account has its own folder (`CLAUDE_CONFIG_DIR`), and Claude Code does the sign-in itself. Werkbote never reads,
  copies or stores credentials. `~/.claude` stays the default account.
- A task from the mailbox can choose neither account nor model. Follow-ups stay with the account of the first task.
- **Werkbote never switches accounts when a limit is reached,** and there is no setting for it. The task waits and later
  continues with the same account: by itself if Claude Code gives a time, otherwise after `werkbote yes <nr>`. Projects
  with other accounts keep running.

## Cleaning up

- `werkbote cleanup` lists ended tasks and, after your yes, deletes their work folders, branches, logs and reports, and on request
  their files in the mailbox (they stay in its Git history). `werkbote cleanup 30` only takes what is older than 30 days. It asks
  separately for every task with changes you haven't taken over. Deleted tasks never start again, and their numbers aren't reused.
- `werkbote project remove <name>` removes a project from Werkbote. The project folder stays untouched.
- `werkbote account remove <name>` only removes the entry. The account's sign-in and folder stay.

## Language

Werkbote detects the language from `LC_ALL`, `LC_MESSAGES`, `LANGUAGE` and `LANG`: German for `de…`, otherwise English. Set it
with `werkbote language en`, `de` or `auto`. Field names, status values and folders in the mailbox are always the same.

To add a language:

1. Copy `src/werkbote/sprachen/en.toml`, for example to `fr.toml`.
2. Translate the texts. Keep the keys, `{placeholders}` and `@MARKERS@` as they are. `anleitung_datei` needs its own file name.
3. Run `tests/parallel.sh`. A test reports missing keys and placeholders.

That's all, Werkbote finds the file by itself. A missing text appears in English.

## Security

**Anyone who can write to your mailbox can trigger work on your PC.** That includes a Claude on the web that was misled by
someone else's text. What protects you:

- Werkbote asks before every task unless you clearly agree otherwise. You turn on automatic mode only locally and per
  project. An approval covers exactly one content.
- Tasks only name entries from your local list, never paths, commands or options.
- Every task runs in its own Git worktree. Only what you confirm with `take` reaches your project.
- A task can't trigger Claude Code commands such as `/config` and can't change the model you set.
- `lesen` (read) has no commands. `bauen` (build) may only change files in the work folder and run the commands you entered.
- Commands run in Claude Code's sandbox: no internet and no writing outside the work folder. Your home folder, `/tmp` and mounted
  drives can't be read either, and the same goes for Claude Code's own read tools. If the sandbox doesn't start, `bauen` stays
  locked. Commands can't connect to other programs on your PC either, such as your other Claude Code sessions.
- If a command needs a tool from your home folder, you open exactly that folder:
  `werkbote project readable <project> <folder>`. Places with credentials can't be opened.
- Commands only see a short list of environment variables. Add more names for a project in `~/.config/werkbote/config.toml`:
  `umgebung = ["NAME"]`.
- MCP servers, plugins, skills, hooks and auto memory are off. Neither your settings from `~/.claude` nor the project's apply, so
  they can't weaken the protection. Your global `CLAUDE.md` isn't read either.
- Every hour, Werkbote checks that the mailbox is still private. If it is public, Werkbote stops.
- Daily limit (20 per project) and at most 5 follow-ups in a row. `werkbote stop` stops at once.
- `bypassPermissions` isn't supported anywhere.

What this does **not** do:

- **The report filter doesn't catch everything.** It removes known token patterns, values from `.env` files, your home
  path and the email addresses in your Git configuration. Unknown formats slip through.
- According to Anthropic, the sandbox isn't a hard security boundary. Commands can still read system files (such
  as `/etc`) and the project with its Git history, and what they print can end up in a report.
- `werkbote open` opens a normal Claude Code session. Sandbox, command list and limits don't apply in it.
- Code you have taken over later runs without a sandbox. Read the diff.
- Your GitHub sign-in protects the mailbox. Use two-factor authentication there.

## Limits

- Your PC must be on.
- So far, Werkbote only starts Claude Code. The interface for other programs is in `programm.py`.
- Every task uses your Claude plan's quota. A set `ANTHROPIC_API_KEY` isn't passed on. If you want to use it,
  add it to `umgebung` for the project. API costs then arise.
- Commands have no internet, so `npm install` doesn't work. Allow single hosts for a project in
  `~/.config/werkbote/config.toml` with `hosts = ["registry.npmjs.org"]`.
- Files that Git ignores (such as `node_modules` or `.env`) are missing in the work folder.
- The project's own Claude settings don't apply. Claude Code still reads a `CLAUDE.md` in the project folder.
- An `@` in the task text reaches Claude Code as `[@ ]`. Otherwise tasks could attach files from outside the project.
- While a task runs, about one commit per minute is added to the mailbox.

## Alternatives

- [Claude Code Remote Control](https://code.claude.com/docs/en/remote-control): the official feature for steering a
  local session from a browser or phone. If you want to follow along and answer yourself, it is usually the better choice.
- [Kualarz/bridge](https://github.com/Kualarz/bridge): hands over tasks through MCP and a local daemon.
- [ctrlrelay](https://github.com/AInvirion/ctrlrelay): works through assigned GitHub issues, opens pull requests and
  asks on Telegram.
- [Tandem](https://github.com/Maxmedawar/tandem): controls running agents such as Claude Code or Codex on several
  computers from one chat, through MCP. Does much more than Werkbote.

## Development

`tests/parallel.sh` runs all tests in a few seconds; `python3 -m unittest` works too but takes about a minute. They use a fake `claude` and don't consume quota. License: [MIT](LICENSE).
