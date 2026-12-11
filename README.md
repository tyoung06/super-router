# Super Router

Claude, ChatGPT, Grok and Cursor working as one AI team on your Mac, on the AI plans you already pay for.

One agent does the work. A different one checks it. When one stalls, the next takes over.

- **A second agent checks every result.** A labeling model names each task's skill, the agent best at it does the work, and a different agent checks it. Only a real problem fails a result, and the first agent gets one round to fix it.
- **Seven teams.** `research-build`, `collab`, `versus`, `redteam`, `vote`, `split` and `plan` put several agents on one task: they research, build, attack and judge each other's work.
- **From an idea to a commit.** Write a spec and get a plan that other agents attacked first. Each step is built in a copy of your files, your tests run in a sandbox, and you land the change as one commit. Auto runs the steps for you inside a call budget.
- **Supervise it from Claude Code.** The router is also an MCP server with 29 tools: a Claude Code session sends jobs, reads results, approves plans and lands changes, and nothing is sent, approved or landed until you answer its prompt. It works from your phone, and it can run a plan overnight.
- **Nothing billed by surprise.** The agents run on your plan logins, and the router refuses to start while a per-token key for one of them is set. The one paid API is an optional labeling model, capped in code.
- **The router itself is local.** A page on 127.0.0.1, one log, and a memory stored and searched on your Mac. Keys live only in `.env`.

**[Everything it does](docs/FEATURES.md)** · [Set it up](docs/SETUP.md) · [Use it](docs/GUIDE.md) · [The MCP server](docs/MAIN-AGENT.md) · [Every rule](docs/RULES.md)

## Try it in one minute

You need a Mac with Git and Python 3.14 (what it's tested on). The python3 that ships with macOS is too old for the pinned packages; install 3.14 from python.org or Homebrew.

Clone this repo (GitHub's green Code button gives the address) into `~/super-router`, then:

```
cd ~/super-router
python3.14 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Add the `sr` command to `~/.zshrc`, then open a new Terminal window. (If you cloned somewhere else, use that folder.)

```
sr() { (cd ~/super-router && .venv/bin/python -m router "$@") }
```

Start the page in demo mode, then open the address it prints:

```
sr serve --demo
```

The demo shows invented tasks. Nothing runs, and you need no accounts.

## Set it up

```
cp .env.example .env
```

Then follow [docs/SETUP.md](docs/SETUP.md): one section per piece, each with the Terminal steps to copy. Only Claude (Claude Code, signed in with your Claude plan) is required. ChatGPT, Grok Bot, Cursor, the labeling model, memory and Git are optional, and [docs/FEATURES.md](docs/FEATURES.md#what-each-piece-adds) says what each one adds.

## Status

A personal project, shared as is. Tested on macOS only: the router refuses to run on any other system. The demo page skips that check, but it too is tested only on macOS. Everything it does is written down, rule by rule, in [docs/RULES.md](docs/RULES.md).

## License

MIT. See [LICENSE](LICENSE).
