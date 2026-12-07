# Laptop setup: VS Code, Claude Code, and GitHub

A one-time setup for your personal laptop.

1. **Install the basics.** [Python 3.10+](https://www.python.org/downloads/), [Git](https://git-scm.com/downloads), and [VS Code](https://code.visualstudio.com/).
2. **Install Claude Code.** Follow the current instructions at [docs.claude.com](https://docs.claude.com/en/docs/claude-code/overview), then run `claude` in the VS Code terminal and sign in.
3. **Create the GitHub repository.** On github.com, create a new public repository named `agent-budget-conformance`. Do not add a README or license; this project already has both.
4. **Push this project.** Unzip the project, open the folder in VS Code, and run in the terminal:

   ```bash
   git init
   git add .
   git commit -m "Initial release: envelope model, scenarios, scorecard, mock adapters"
   git branch -M main
   git remote add origin https://github.com/<your-username>/agent-budget-conformance.git
   git push -u origin main
   ```

5. **Check it runs.** `python -m unittest discover -s tests` should report all tests passing, and `python -m budgetcheck` should print the scorecard.
6. **Next step.** Install [Polar](https://lightningpolar.com/) (it needs Docker Desktop), then ask Claude Code to work through [ADAPTERS.md](ADAPTERS.md), starting with a script where one Polar node pays another.
