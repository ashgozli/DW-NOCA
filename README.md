# DW-NOCA

See what an agent does on its computer, live and afterwards.

DW-NOCA is a viewer for NVIDIA [NOCA](https://github.com/NVIDIA/NOCA) agents. It is a community project, not made or endorsed by NVIDIA.

A NOCA agent works by itself on the desktop of a virtual machine (VM). DW-NOCA shows you that work in your browser. Every agent is on one canvas, with a picture of its desktop and the steps of its plan. It can ask you before the agent acts, it records every step so that you can replay a run later, and it compares what the agent says it did with what the records and the VM show.

![The canvas: one agent with a picture of its desktop, and lines to its planner, its two steps and its assessor. The agent and the step that wait for an answer are white.](docs/canvas.png)

DW-NOCA runs on your own computer and keeps its recordings there. It is early software, so expect rough parts. The pictures on this page are from a real run with a small open source model.

## What you can do with it

- **See every agent on one canvas.** Each agent is a node with a picture of its desktop. Lines lead to the parts of its work: the planner, one node for each step of the plan, and the assessor. Each step shows the desktop as its own last action left it, so you see what every part did. Drag to move, pinch or scroll to zoom. The agent that waits for you is the most visible thing at any zoom, and the browser tab counts how many wait.
- **Open an agent.** A click opens it large: its live desktop (view only) with the pointer and a mark where the next click lands, beside a numbered log of what it does.
- **Approve or deny each action.** You can also write what the agent should do instead, or stop it. The card shows the whole call, with every value it sends. A long call must be scrolled to its end before you can approve it, and characters that cannot be seen are drawn as codes such as `\u202e`.
- **See who decided.** Every answer to a question of the agent is written down before it is sent: who gave it (you, a permission setting, or DW-NOCA's own "look again"), what was shown, and when.
- **Replay a run.** Play a finished run back step by step, with a picture before and after each action, the model calls that were asked again, and the whole request as NOCA received it. This also works while NOCA is off.
- **Check the agent's claims.** For everything the agent says it finished, DW-NOCA checks that the evidence exists, that the action worked, that the numbers and quotes came from a tool, and that the files are really in the VM. No model is asked for this.
- **Use a local model.** Any model server with an OpenAI-compatible chat API works, for example Ollama. For small models, DW-NOCA adds short reminders about NOCA's tools and asks the model again when a reply has no usable action.

## A closer look

### It asks before the agent acts

![The opened agent: its live desktop on the left, the numbered log and the question on the right](docs/approval.png)

You see the whole call, not a summary of it.

<img src="docs/card.png" alt="The question: the tool, each value it sends, and the buttons Approve and Deny with the same weight" width="430">

### It shows what happened, and checks what the agent says

![The replay: the steps on the left with who approved each one, the desktop in the middle, and the checked claims on the right](docs/replay.png)

The list shows each step with its number, the answers in between and who gave them. The right side shows each thing the agent says it finished, and what backs it.

## What you need

- NOCA 0.0.2 with a sandbox that is linked to a Linux VM (X11 and noVNC, as in NOCA's own Ubuntu VMs)
- macOS or Linux, and Python 3.11 or newer. DW-NOCA needs no other Python packages.
- a model server with an OpenAI-compatible chat API, for example Ollama, and a model that supports tool calls and pictures. Small open source models work.
- enough free memory for the VM and the model together. On a Mac, `up` does not start while less than a quarter of the memory is free.

## Install

```bash
git clone https://github.com/ashgozli/DW-NOCA && cd DW-NOCA
python3 -m venv .venv && .venv/bin/pip install .
.venv/bin/deskwitness setup
```

This installs one command, `deskwitness`. `setup` finds your NOCA agents. If Ollama runs on this computer, it also takes the model that NOCA is set up to use. You can change both later under Settings in the page.

## Use it

**1. Start it.**

```bash
.venv/bin/deskwitness up
```

`up` starts what does not run yet (Colima if you use it, NOCA's gateway and router, the VM, and Ollama on a Mac) and opens the page in your browser. Keep that window open.

**2. Open an agent.** The page shows the canvas. Click an agent to open it.

**3. Give it a task.** Write what the agent should do, and choose how often it asks you: "Ask before clicks, typing and commands", "Ask before every step" or "Never ask". Then choose "Send".

**4. Answer its questions.** When the agent wants to act, a card shows the whole call. Choose "Approve" or "Deny", or write what it should do instead. "Stop" ends the task.

**5. Replay the run.** When the task has ended, "See the replay" plays it back step by step and shows the claim check. "Tasks" lists the earlier runs of an agent.

**6. Stop it.** Press Ctrl-C in the window where `up` runs. Then free the memory:

```bash
.venv/bin/deskwitness down
```

`down` stops only what `up` started.

Good to know:

- If something does not start, `up` says what it was and stops what it had already started.
- If `down` says that the VM did not switch off, the VM is usually installing its own updates. Run `down` again a few minutes later.
- `deskwitness serve` starts only the page, for a NOCA that already runs or to look at old runs.
- While the page runs, NOCA's model calls go through DW-NOCA, so that it can show and record them. Your `~/.noca/router.yaml` is saved first. It is put back when you stop the page with Ctrl-C, and `down` does it if the page ended another way. Changes you make to NOCA's router in between are lost.

### NOCA on another computer

Run `scripts/connect.sh user@server` on your own computer. It opens the page through SSH. Before it asks the server for a sign-in link, it checks that the page it reached through the connection is the one on the server.

### Tasks that make documents

`scripts/vm-packages.sh` installs Office tools in the VM. Run it inside the VM. It is optional.

## Signing in

There is no password and no lasting key. A browser gets in with a link that works once, for two minutes.

```bash
.venv/bin/deskwitness open
```

`open` opens the page in your browser, signed in. `deskwitness link` prints such a link instead, for another browser on the same computer. Both ask the running page first and give nothing to another program that happens to listen on the same port.

On a Mac, `open` hands the link to the browser without showing it. On Linux it prints the link for you to open, because every way to start a browser there would show the link to the other accounts on the computer.

Signing in gives the browser two things: a cookie, and a key that it keeps for the page's own address and port. Changing anything needs both, and so does reading the settings or the address of the VM's desktop. A cookie alone belongs to the whole computer name and not to one port, so it must not be enough: the VM's desktop is served from another port of the same computer. Looking at runs, pictures and files needs only the cookie.

A sign-in ends after 12 hours, and when the page is started again. "Sign out all browsers" in Settings ends all of them at once.

## Reading the claim check

| Result | Meaning |
|---|---|
| Backed by evidence | The evidence is real, the action worked, and the values match |
| Look yourself | It needs a person, for example because the evidence is a picture |
| Not backed | No evidence, or a value that no tool returned |
| Does not match | The evidence does not exist or failed, or the file is not there |

"Backed" does not prove that the work is right. An agent can do the wrong thing correctly, or leave a mistake out. The records come from NOCA, and the file check runs inside the VM that the agent controls, so the check finds honest mistakes, not a VM that was taken over.

## Your data

Everything DW-NOCA keeps is in two folders in your home folder, on the computer where you run it. Cloning the repository does not make them: DW-NOCA makes them when you first run it, and only your account can read them. DW-NOCA sends nothing to anyone else. It talks only to your NOCA, your VM and the model server you chose.

| Folder | What is in it |
|---|---|
| `~/.local/share/deskwitness` | The recordings, one folder for each run |
| `~/.config/deskwitness` | Your settings, the model's API key and the password of the VM's desktop if you gave them, and what the sign-in needs |

To use other folders, set `DESKWITNESS_DATA` and `DESKWITNESS_CONFIG`.

### Deleting

- **One recording:** open its replay, choose "Delete recording" and confirm. The run's folder is removed from the disk at once. It does not go to the Trash, so it cannot be brought back.
- **All recordings:** stop the page, then delete the folder: `rm -rf ~/.local/share/deskwitness`
- **Everything of DW-NOCA:** run `deskwitness down` first, so that NOCA has its own router file back. Then delete both folders above and the folder you cloned.

NOCA keeps its own records of each task inside its sandbox, and the files an agent made stay in the VM. DW-NOCA does not delete those.

### What a recording holds

- **Text is always kept:** the request, the model's replies, the tool calls and their output, your answers, and the start of the files a run names. The switch "Keep a picture of the desktop after each action" in Settings turns only the pictures off.
- **Pictures** can show anything that was on the VM's screen.
- **What you type** in answer to the agent goes to the agent and the model as plain text, and stays readable in the recording. Neither DW-NOCA nor NOCA ever needs the password of your computer, so never type a password or a key there.
- **Who decided** is in `decisions.jsonl` in each run's folder. The file only grows: one line for each answer, with who gave it, a fingerprint of the question as it was shown, the answer, the reason for an automatic one, and the time.
- **Size.** A recording takes about 0.4 MB for each action, and recordings are not cleaned up by themselves. One picture can take up to 40 MB, one run up to 256 MB, and all runs of one agent up to 4 GB. When a limit is reached the run goes on, recording stops, and the page says so.

### Keys and passwords

The model's API key is never sent back to the page. The password of the VM's desktop is: your browser signs in to that desktop itself, so the page gets the password inside the desktop's address. A password you typed in Settings is removed when the desktop's address or the VM changes.

## Safety

- The agent has a browser and a shell in the VM. Don't give that VM your real accounts or access to your network.
- Web pages can contain text that tries to trick the agent. With "Never ask", nobody checks before it acts.
- With "Ask before clicks, typing and commands", steps that only look at something are approved without you. The log and the replay say so at each of them. This happens only when DW-NOCA itself saw the model ask for exactly that step: the model's replies pass through DW-NOCA on your computer, outside the agent's reach. If a question differs from what the model asked for, the card says so and waits for you.
- The questions come from NOCA, and NOCA decides which steps it asks about. NOCA 0.0.2 has been seen to ask before browser steps, terminal commands, and commands and file writes in its own sandbox. It is not confirmed that it asks before raw mouse and keyboard steps (`computer_action`), so don't rely on a question there.
- NOCA keeps its questions in the sandbox where the agent works. An agent that rewrites NOCA's own files there could show you one step and do another. DW-NOCA cannot close that by itself, so an approval protects you from an agent that makes mistakes or was tricked by a page, not from one that has taken over its sandbox.
- A web page chooses the names of its own buttons. The card names the item by its number. What the page calls it is shown on a line of its own, and only when the VM reads the same name from the item itself. Look at the mark in the work window too.
- The page listens only on `127.0.0.1`, and the live desktop inside it is view only. Don't put it on the internet.
- Over `ssh`, DW-NOCA gives the VM no way back to your computer: no agent, no X11 and no forwarding.

## Known limits

- One task at a time for each agent. That is a NOCA limit.
- Several agents at once work in the automated tests, but have not been tried with two real VMs.
- It has been used for real on macOS with NOCA 0.0.2 and small open source models. Linux and connections over SSH have not been tried yet.
- Small models make many mistakes, above all with clicking.
- It reads NOCA's task database directly, so a new NOCA version can break it.

## Development

```bash
pip install -e '.[test]' && pytest
```

The tests need no VM and no model. `tests/test_flow.py` uses the pages in Chrome with a pretend NOCA, and is skipped where Chrome is not installed. `DESKWITNESS_PORT` (8765) and `DESKWITNESS_TAP_PORT` (8766) change the ports.

## Credits

DW-NOCA started from [noca-ui](https://github.com/jpliem/noca-ui), made by [Jonathan Putra (jpliem)](https://github.com/jpliem) and shared under the Apache 2.0 license. The base comes from that project: the chat page, the live desktop with the agent's pointer and click marks, the approvals, the settings page, and the way it follows NOCA and the model. Thank you!

DW-NOCA adds the canvas, the replay, the claim check, the record of who decided, the one-time sign-in, help for small models, starting and stopping NOCA, and its own look. Each file that came from noca-ui says so in its first lines, and noca-ui's own repository shows what it was before. jpliem is not involved in DW-NOCA, so please report problems with it here.

The agent itself is [NOCA](https://github.com/NVIDIA/NOCA) by NVIDIA. Thank you to the NOCA team and its contributors.

## License

Apache 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). NVIDIA and NOCA are names of their owners. This project is not made or endorsed by NVIDIA.
