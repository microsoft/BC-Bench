# Running Experiments

This document assumes you are either using the upstream repo, or you have already forked BC-Bench and completed the [setup](CONTRIBUTING.md#after-forking) (runners, secrets, dataset).

## What is an Experiment?

An experiment compares agent performance under different configurations against the **same dataset and the same category**. Typical examples:

- Toggling custom instructions / skills / a custom agent
- Adding an MCP server (e.g. the AL MCP) and measuring impact
- Comparing models under the same setup
- Comparing harness versions while keeping the model and configuration fixed

The dataset, category, evaluation pipeline, and result format stay constant. Configuration experiments change [`src/bcbench/agent/shared/config.yaml`](src/bcbench/agent/shared/config.yaml) and the files it references; harness-version comparisons change the installed CLI or engine revision instead.

> If you want to evaluate a **different kind of output** (e.g. code review instead of bug fix), that's a new category, not an experiment — see [CATEGORIES.md](CATEGORIES.md).

## Configuring an Experiment

All configurations live in [`config.yaml`](src/bcbench/agent/shared/config.yaml):

| Setting | Default | What it does |
|---|---|---|
| `instructions.enabled` | `false` | Copy the **entire** `instructions/<profile>/` folder (instructions + skills + agents) into the target repo before running the agent |
| `skills.enabled` | `false` | Copy **only** `instructions/<profile>/skills/` |
| `agents.enabled` and `agents.name` | `false` | Copy **only** `instructions/<profile>/agents/` and pass `--agent=<name>` to the CLI |
| `mcp.servers` | _(none)_ | List of MCP servers to register |
| `plugins` | _(all disabled)_ | List of agent plugins to load for the run — one entry per plugin, local or cloned from GitHub at a revision, passed to the CLI via `--plugin-dir` |

Note: `instructions.enabled: true` is a superset — you don't also need to enable `skills` or `agents` to get them. Use `skills`/`agents` when you want to isolate the effect of just that piece.

For local `bcbench run` and `bcbench evaluate` runs with Copilot or Claude, `--config <file>` uses another config file in place of the shipped one.

### Custom instructions / skills / custom agents

Files live under `src/bcbench/agent/shared/instructions/<profile>/`, where `<profile>` is the dataset entry's `customization_profile`. Repo-grounded categories derive it from the repo path with `/` replaced by `-` (e.g. `microsoft/BCApps` -> `microsoft-BCApps`), which reproduces the customization a developer would already have checked in. Categories that scaffold their own workspace and have no repo (e.g. `data-query`) name their own folder and place it alongside the repo-keyed ones.

The files checked in today are **placeholders**. Replace them with whatever you want to test — your own AGENTS.md, your own skills, your own agent definitions — then toggle the corresponding flag in `config.yaml`.

```bash
instructions/
└── microsoft-BCApps/
    ├── AGENTS.md                  # renamed at runtime per agent
    ├── agents/
    │   └── ALTest.agent.md
    ├── skills/
    │   └── al-test-generation/
    │       └── SKILL.md
    └── instructions/
        ├── codeunits.instructions.md
        └── ...
```

At runtime we copy this folder into the target repo:
- **Copilot**: `<repo>/.github/` (`AGENTS.md` -> `copilot-instructions.md`)
- **Claude**: `<repo>/.claude/` (`AGENTS.md` -> `CLAUDE.md`)

### Agent plugins

A [plugin](https://docs.github.com/en/copilot/concepts/agents/about-plugins) is a distributable folder bundling skills, custom agents, hooks, and MCP/LSP server configs. `plugins` is a list with **one entry per plugin**, each toggled by its own `enabled` (default `false`):

| Key | Required | What it does |
|---|---|---|
| `name` | yes | Plugin name; also how it is recorded on the result |
| `source` | yes | `local` (a folder on this machine) or `github` (cloned at runtime) |
| `path` | yes | Plugin root — an **absolute** path for `local`; relative to the clone for `github` (`"."` when the repo *is* the plugin) |
| `repo` | `github` | `owner/repo` |
| `revision` | `github` | A commit SHA (pinned) |


Entries are parsed into [`PluginConfig`](src/bcbench/types.py), and each enabled plugin is passed to the CLI as `--plugin-dir <path>` (repeatable, supported by both agents), so it is loaded for that single session only. `github` plugins are shallow-cloned with `gh repo clone` into the gitignored `<bc-bench>/.bcbench/`, deliberately outside the repo under evaluation so plugin content never reaches its diff or the agent's working directory.

Results record `ExperimentConfiguration.plugins` as `"<name>@<revision>"` / `"<name>@local"`. A `local` path is machine-specific and won't reproduce in CI, so switch to a `github` revision for a shareable run.

### Comparing harness versions

A harness-version experiment is a configuration experiment that changes a pin instead of `config.yaml`, so it follows the same process: a branch, the pin update, a BC-Bench version bump per the [versioning policy](CONTRIBUTING.md#versioning-policy), and a draft PR describing what is being evaluated. CLI pins live in [`.github/actions/install-agent-harnesses/action.yml`](.github/actions/install-agent-harnesses/action.yml) and, for the evaluation pipeline, [`.azuredevops/templates/copilot-evaluation-jobs.yml`](.azuredevops/templates/copilot-evaluation-jobs.yml). The version that actually ran is recorded on every result as `agent_version`, which keeps revisions in separate aggregates without changing `ExperimentConfiguration`.

### Encouraging plugin usage

Loading a plugin makes its capabilities **available** — it does not guarantee the agent **uses** them. What it takes depends on what the plugin contributes:

- **MCP servers / hooks are non-discretionary.** An MCP server's tools and a plugin's hooks are loaded every run and exercised automatically (a `SessionStart` hook can even inject context). Nothing extra is needed to test these.
- **Skills are discretionary.** The agent *sees* the loaded skills (they appear in the model's available-skills list, verified — including task-relevant ones like `systematic-debugging` for a bug-fix), but only invokes one when it judges it worthwhile. On a well-specified task (bug-fix, code-review) it typically just does the work directly and invokes nothing. So to test a **skill** plugin you must *encourage* usage.

To encourage a skill, use the **custom instructions** lever (`instructions` toggle → the repo's `AGENTS.md`): even a light nudge flips skill usage on. Append a subtle nudge like the one below to the target repo's `AGENTS.md` (under `src/bcbench/agent/shared/instructions/<profile>/`) and set `instructions.enabled: true`:

```md
## Using your skills
You have optional skills available through the `skill` tool. When you start a task, briefly consider whether one of them fits — and if it does, use it.
```

Because `instructions` is recorded on the result (`custom_instructions=True`), "plugin + nudge" is a clean, attributable experiment arm — keep the nudge subtle so you can separate the plugin's effect from the nudge's.

## Before You Start

Articulate what you expect to see before triggering anything. A short hypothesis — *"enabling custom instructions should improve resolution rate by ~X% because…"* — makes it much easier to interpret results and decide whether a follow-up run is worth the cost.

## Running an Experiment

### 1. Land your changes

Edit [`config.yaml`](src/bcbench/agent/shared/config.yaml) and add any instruction/agent/skill files, or — for a harness-version experiment — update the pin (see [Comparing harness versions](#comparing-harness-versions)). Then open a draft PR using the [template](#experiment-pr-template) below. The PR will not be merged, only serve as an entry point so people can see what exactly is being evaluated.

### 2. Smoke-test locally on a single entry

Before burning CI minutes, run one entry on your machine to confirm the config loads and the agent picks up your instructions/skills/agents:

```bash
uv run bcbench run copilot microsoft__BCApps-5633 --category bug-fix --repo-path /path/to/BCApps
```

This only generates a patch (no build/test) and finishes in a couple of minutes.

### 3. Test run (4 entries)

Queue the Copilot evaluation Azure DevOps pipeline ([`.azuredevops/copilot-evaluation.yml`](.azuredevops/copilot-evaluation.yml)) on your experiment branch:

- **`Entries`:** `test` (default — runs 4 random entries, nothing is uploaded)
- **`Copilot model`**, **`Category`**, **AL MCP / AL LSP / BC MCP**: as needed

This catches configuration mistakes cheaply. Do not skip it.

### 4. Single full run

Once the test run passes, do one full-dataset run before committing to repeated runs: queue the pipeline again with **`Entries`** set to `full`. For scripted requests to this pipeline, replace `test_run: true` with `entries: test` and `test_run: false` with `entries: full`.

Review the summary in the pipeline log. If anything looks off (unexpected errors, scores far from prior baselines), investigate before spending more compute.

### 5. Repeated full runs (typically 5)

Agent runs are noisy, so a single number isn't trustworthy. For results you intend to publish or compare, queue the same full run several times (typically 5 in total). Queue them from the same commit, so every run evaluates the same configuration.

Each full run uploads its scores and publishes its `evaluation_summary.json` in the `summary_<attempt>` pipeline artifact. To publish a run to the leaderboard, download it and open a PR with the result of `uv run bcbench result update <path>/evaluation_summary.json`.

### 6. Reviewing results

- The summarize job prints per-run scores in the pipeline log.
- Download the pipeline artifacts locally.
- For deeper analysis, see `notebooks/bug-fix/` and `notebooks/test-generation/`.

## Optional code-review suites

For a fixed subset, select **`code-review`** and pick a suite under **`Entries`**. The [manifest](dataset/codereview-suites.json) references ordered IDs in the same [dataset](dataset/codereview.jsonl). These small public suites are **diagnostics, not model rankings or holdouts**. All four canary cases are also in `quality-v1`; do not count them twice.

| Suite | Use |
|---|---|
| `canary-v1` | Quick regression check: two changes requiring findings and two clean controls. |
| `functional-v1` | Upgrade behavior: existing enum values, unreleased schema and obsoletion. Select `functional-v1:<domain>/<slug>` for one exact article within this suite. |
| `quality-v1` | Repeat comparisons on three positive cases and three controls across upgrade, events, API scope, error handling and performance. A small comparison panel, not an estimate of full-dataset performance. |

Membership reflects the kind of change and available project context, not historical scores. Article selection uses expected-comment and entry-level annotations, not ignored comments. It selects **whole cases** before evaluation; it neither changes scoring nor passes the article or suite to the reviewer.

None of the v1 article selections measures an article's effect. Each has only one side of the comparison. For a clean-only selection, inspect incorrect comments: recall and recall-based scores are undefined (`null` in the suite summary). To qualify a future article, independently verify both a required finding tagged with that article and a clean control tagged in entry metadata with neither expected nor ignored comments. Only then list the article in the suite's `verified_articles`. The resolver checks both annotations; eligibility alone does not establish an effect.

Preview without running a model:

```bash
uv run bcbench dataset list --category code-review --review-suite canary-v1
uv run bcbench dataset list --category code-review --review-suite functional-v1:upgrade/enum-values-additive-at-end
```

Do not combine `--review-suite` with `--test-run` or `--modified-only`. When summarizing locally, pass the same `--review-suite` to `bcbench result summarize`. It requires exactly one result per selected ID. The pipeline keeps `review_suite_summary.json` and the per-case results in `review_<selection>_<attempt>` (replacing `:` and `/` with `_`). Download the artifact before the run expires to keep a longer history. Suite runs skip Kusto upload and `bcbench result update` rejects their summaries.

The `review_suite` object records `scope: suite`, `name` (including the exact filter), ordered `instance_ids`, `task_set_id` (IDs only, independent of order) and `content_sha256` (selected source rows in manifest order). Match these **and** the benchmark version and evaluation settings before comparing runs. Even article selections validate the entire parent suite's pin before filtering. The pin is SHA-256 of the UTF-8 JSON array of source rows in manifest order, serialized with Python `json.dumps(rows, sort_keys=True, separators=(",", ":"))`. If membership or content changes, publish a new version instead of replacing a pin. Retire old choices from the active manifest and pipeline together; use the original commit to replay them.

---

## Experiment PR Template

```markdown
## Experiment Description


### Configuration Changes

- [ ] Custom instructions (`instructions.enabled: true`)
- [ ] Skills (`skills.enabled: true`)
- [ ] Custom agents (`agents.enabled: true`, name: ___)
- [ ] MCP servers (list below)
- [ ] Plugins (name + `local` path or `repo`@`revision`)
- [ ] Harness version (CLI version: ___)
- [ ] Other (describe)

### Agent & Model

- **Agent:**
- **Model:**
- **Category:** <!-- bug-fix | test-generation | ... -->

### Hypothesis / Expected Outcome


## Notes

```
