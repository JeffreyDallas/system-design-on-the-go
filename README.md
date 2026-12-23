# System Design on the Go 🎧

**Two engineers. One problem. Better architecture.**

An open-source, agent-friendly system that turns system-design sources and engineering problems into a **two-engineer collaborative podcast**—not an interview, not a narrated article. An AI design brief drives real discussion of constraints, alternatives, operational behavior, and trade-offs. The result is a hosted MP3, a dedicated GitHub Pages episode, a **collapsed-by-default transcript**, source references and RSS.

> **Status:** Working project with offline-tested site generation, CLI orchestration, ElevenLabs/Google/local TTS and Cloudflare R2 integration. The included episodes were produced end to end with live API calls and R2 uploads; reproducing that requires *your own credentials*, and GitHub Pages deployment requires your own repository.

## Table of contents

- [How it works](#how-it-works)
- [Contributor episode workflow](#contributor-episode-workflow)
- [Quick start](#quick-start)
- [Create an episode, with review](#create-an-episode-with-review)
- [AI services and audio choices](#ai-services-and-audio-choices)
- [Cloudflare R2 setup](#cloudflare-r2-setup)
- [GitHub Pages setup](#github-pages-setup)
- [Agent Skills](#agent-skills)
- [Safety, reliability and limitations](#safety-reliability-and-limitations)
- [Tests](#tests)
- [Project layout](#project-layout)

## How it works

```text
Public HTTPS articles / local text + engineering problem
      │
      ▼
Source extraction → design brief (source-grounded facts, assumptions, alternatives)
      │
      ▼
 Two peer engineers' original dialogue (OpenAI Responses API)
      │
      ▼
 [Review checkpoint: edit episode.json / approve]
      │
      ▼
 Speaker A / Speaker B TTS (ElevenLabs; cached per dialogue turn)
      │
      ▼
 ffmpeg single MP3 → Cloudflare R2 (content-addressed URL)
      │
      ▼
 GitHub Pages /episodes/<slug>/ + native HTML5 player + closed transcript
      │
      └── RSS podcast feed /feed.xml
```

## Contributor episode workflow

Contributors only need to submit an issue with:

- a system-design topic;
- one to eight public HTTPS resource links; and
- an optional focus, such as scale, failure modes, or trade-offs.

| Step | Owner or trigger | Result |
| --- | --- | --- |
| 1. Propose | Contributor opens an **Episode proposal** issue | Topic and resources are captured; no repository changes are required. |
| 2. Accept | Repository owner adds `episode/accepted` | `generate-episode-draft.yml` uses the issue body from the label event, creates the design brief and draft `episode.json`, opens a draft PR, and comments the PR link on the issue. |
| 3. Review | Maintainer reviews the draft PR | The script is checked for technical accuracy, supported claims, and meaningful contributions from both engineers. |
| 4. Approve | Maintainer adds `episode/production-approved` and merges the PR | The reviewed episode is added to `main`. |
| 5. Produce | Merge triggers `produce-approved-episode.yml` | The workflow verifies the reviewed revision, renders TTS, uploads audio to R2, and commits the publication. It then calls CodeQL and the Pages deployment workflow. |

Production compares the episode's editorial content on `main` with the approved merge, then pins the verified checkout for rendering. Changes to that content require another approved merge. Production runs are queued so each run can commit and deploy in order.

### Dry runs and configuration

- Dispatch either workflow from `main` with `dry_run: true` (the default) to verify the plan without paid calls or writes. For a manual draft, review the issue body and supply the printed `body_sha256` when dispatching the paid run. For a production retry, supply the PR number of the approved merge into `main` in **Produce approved episode**.
- Create the `episode-draft` and `episode-production` environments in GitHub. Restrict both to the `main` branch and add required reviewers where your plan supports them. Store `OPENAI_API_KEY` in `episode-draft`. Store the TTS and R2 secrets in `episode-production`. Move any copies out of repository-level secrets and the old `workflow` environment. Configure the associated model, voice, and R2 variables in the relevant environment.
- Protect `main` with required checks and review, and dismiss stale approvals on new commits. The production workflow needs permission to push its publication commit, and the draft workflow needs permission to open pull requests. Restrict the `github-pages` environment to `main`.

For local review, use `sd-podcast new` to create a draft, inspect and edit `episodes/<slug>/episode.json`, then explicitly run `sd-podcast run --slug <slug> --approve` only after accepting the script. Unchanged approved scripts and cached TTS segments are reused to avoid duplicate cost.

## Quick start

Requires **Python 3.11+** and `ffmpeg` + `ffprobe` (`brew install ffmpeg` on macOS; `sudo apt install ffmpeg` on Ubuntu).

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
# Fill in your own keys (never commit .env)
```

The template is the hidden root file [.env.example](.env.example); use `ls -la` or enable hidden files in your editor if it is not visible.

Preview the generated site locally:

```bash
python -m http.server 8000 --directory docs
# Open http://localhost:8000/
```

## Create an episode, with review

```bash
sd-podcast run \
  --source 'https://redis.io/docs/latest/develop/use/patterns/' \
  --source 'examples/rate-limiter-notes.md'
```

The sources determine the episode title, engineering problem, and safe slug automatically. **This first invocation stops** after generating the design brief and `episode.json`. Open and edit the canonical `episode.json` if needed; check that both engineers contribute, no source facts are invented, and technical trade-offs hold up. The generated slug is printed by the command. Then:

```bash
sd-podcast run --slug distributed-rate-limiter --approve
```

That second command renders voice audio, uploads it to R2, records the public MP3 URL and rebuilds the Pages website. `--approve` is an explicit skip/confirmation of the review checkpoint. For an unattended one-command run, include `--approve` in the *first* command. You can also run the stages independently:

```bash
sd-podcast new        --source '...'
sd-podcast render     --slug ...
sd-podcast upload     --slug ...
sd-podcast publish    --slug ...
sd-podcast build-site
```

For an agent-style guided session, run:

```bash
sd-podcast interactive
```

The command asks only for the number of source resources, then collects each URL or local `.md`/`.txt` path as a numbered input. It uses one compact, low-output model pass over the resources to infer a concise episode title, engineering problem, and safe slug before starting the design brief and dialogue stages. By default it pauses at the human review checkpoint before paid audio, upload, and publication; use `sd-podcast start` as a shorter alias, or add `--approve` only for an intentionally unattended run.

An unchanged existing script is reused. Changed script turns must be reapproved; TTS segments are cached by voice/model/content; the final MP3 is stored locally only, outside Git. Publishing does not automatically push to GitHub, and you can stop before any paid step.

CLI operations report each blocking failure with an actionable next step and exit nonzero on failure. Transient speech and R2 upload errors use bounded exponential retries; rerunning a partially completed render reuses completed cached segments, and content-addressed uploads avoid duplicate media objects.

Each generation/render/upload/publish step writes a local, git-ignored `episodes/<slug>/run-report.json` and prints measured model usage, TTS characters actually synthesized (cached segments are excluded from the cost estimate), and estimated USD cost. Token counts come from API responses; estimates use the configured/default rates and mark the total unavailable when a model or provider has no rate.

## AI services and audio choices

- **Dialogue:** OpenAI Responses API, `SCRIPT_MODEL` configurable (`gpt-6-luna` example default). Two-pass generation: design brief then conversation; all source content is untrusted input.
- **Audio:** ElevenLabs Text-to-Speech REST API, distinct `ELEVENLABS_VOICE_A` and `ELEVENLABS_VOICE_B`, default `eleven_multilingual_v2` for stable, long-form voice consistency. Select voices from the official library and specify voice IDs in `.env`.
- **Free local audio testing:** Set `TTS_PROVIDER=local` on macOS to use built-in `say` voices (`LOCAL_VOICE_A` and `LOCAL_VOICE_B`) and ffmpeg, with no ElevenLabs API calls. This is useful for validating the pipeline; use ElevenLabs for production voice quality.
- **Google Cloud audio:** Set `TTS_PROVIDER=google`, provide `GOOGLE_CLOUD_AUDIO_API_KEY`, and configure distinct `GOOGLE_VOICE_A` and `GOOGLE_VOICE_B` voice names. The pipeline synthesizes each turn with the selected speaker voice and joins the resulting MP3 segments.
- **Self-hosted Qwen3-TTS:** Install the optional dependency with `uv sync --extra qwen`, set `TTS_PROVIDER=qwen3`, and configure `QWEN_TTS_MODEL`, `QWEN_TTS_VOICE_A`, and `QWEN_TTS_VOICE_B`. The default 0.6B CustomVoice model uses Qwen's built-in English `Aiden` and `Ryan` speakers. Qwen is loaded lazily and each segment is cached, so normal installs do not download model weights. Qwen's README recommends a fresh Python 3.12 environment; GPU acceleration is strongly preferred for practical render times.

  Qwen3-TTS is useful for local development and self-hosting, but it is not free infrastructure: model downloads, memory, electricity, or rented GPU time still have costs. The project sends the clean transcript plus delivery instructions to the provider; `[pause]`, SSML, and provider markup are never stored in the transcript.

Google Cloud setup example:

```env
TTS_PROVIDER=google
GOOGLE_CLOUD_AUDIO_API_KEY=your-google-cloud-api-key
GOOGLE_TTS_LANGUAGE_CODE=en-US
GOOGLE_VOICE_A=en-US-Neural2-F
GOOGLE_VOICE_B=en-US-Neural2-J
```

To try local audio without ElevenLabs, set these values in `.env`:

```env
TTS_PROVIDER=local
LOCAL_VOICE_A=Samantha
LOCAL_VOICE_B=Alex
```

Check installed voice names with `say -v '?'`, then run the normal approved `render` command. Local audio is for development and still produces the same MP3 format and 20-minute validation path.
- **Editing/assembly:** ffmpeg joins per-turn MP3 files into a single standardized MP3; ffprobe validates duration.
- **Alternative providers:** Both script creation and speech synthesis are intentionally isolated in `writer.py` and `tts.py`. Replace or add a provider without changing the rest of the pipeline. OpenAI's older Speech API TTS models are scheduled to shut down in January 2027, so this starter does not depend on them.

**Cost note:** AI services bill usage. Labeling a proposal can start paid generation, and merging an approved episode into `main` can start paid TTS. Manual dispatch defaults to a dry run.

## Cloudflare R2 setup

1. Create an **R2 Standard** storage bucket, e.g. `system-design-audio`.
2. Configure public access for the *media* bucket using a Cloudflare custom domain (preferred for production traffic) or an `r2.dev` endpoint (rate-limited and intended for development; the two included episodes currently use one); test public HTTPS access. Consider CORS for custom player clients (native HTML audio commonly works without it).
3. Create a **bucket-scoped API token** with the minimum permissions needed for uploads. Avoid admin account tokens.
4. Put the account ID, bucket name, access keys and public HTTPS base URL into `.env` (see `.env.example`). Keep the access keys private. Set the same public URL as `audio_base_url` in `site.json` to bind the site to its audio host.
5. Media is stored at `episodes/<slug>/<content-hash>.mp3`. On reruns, this key is stable for unchanged audio. Uploaded objects are public by design; do not upload private recordings.

R2 Standard's published free tier is 10 GB-months storage, with request allowances; R2 has no egress fees but can still charge for storage/operations above allowances. See [R2 pricing](https://developers.cloudflare.com/r2/pricing/).

## GitHub Pages setup

1. Create a new GitHub repository named **`system-design-on-the-go`**, upload these files, and set the default branch to `main`.
2. Set `site_url` in `site.json` to `https://YOUR-USERNAME.github.io/system-design-on-the-go/` or your custom domain. Set `repo_url`, `name`, `description` and `author` as desired.
3. In the repo open **Settings → Pages → Build and deployment → Source: GitHub Actions**.
4. Push to `main`. The Pages workflow runs tests, audits the locked dependencies, validates episode release metadata, and deploys HTML, CSS, and RSS. The production workflow explicitly calls Pages after a bot publication commit.
5. New published episodes appear at `/episodes/<slug>/`. The `<details>` transcript is initially closed; its contents remain readable and accessible without JavaScript.
6. RSS is at `/feed.xml` and includes only episodes that have real public audio URLs. Submitting the feed to podcast directories is optional and may need additional metadata/artwork.

GitHub Pages has usage limits. **Do not commit the large MP3s:** the source repo has a recommended 1 GB limit and Pages a soft 100 GB/month bandwidth limit. Audio streams directly from R2.

## Agent Skills

These are portable [`SKILL.md`](https://agentskills.io/specification) folders, discoverable by Codex, Cursor and other agents that support the format:

| Skill | Purpose |
|---|---|
| `.agents/skills/source-to-dialogue/` | Extract, ground, and review the collaborative script |
| `.agents/skills/dialogue-to-audio/` | Keep consistent speakers, cached TTS and MP3 QC |
| `.agents/skills/publish-episode/` | Upload to R2, build player, transcript, RSS |
| `.agents/skills/podcast-orchestrator/` | End-to-end run, checkpoints, idempotency, review controls |

Agents should read `AGENTS.md` then the task-specific skill, and operate the deterministic CLI rather than independently fabricating success status or publishing credentials.

## Safety, reliability and limitations

- **Source trust:** The LLM receives source text as untrusted data. The source fetcher validates DNS results and connects to a validated public address for every HTTPS request and redirect. TLS still verifies the original hostname. Use isolated network egress if exposing the fetcher as a service.
- **Code and CLI in sources:** Markdown fences and HTML code blocks are retained as non-spoken technical evidence for grounding, while the narrative source passed to dialogue generation omits them. The brief may preserve their architectural implications, but the spoken script must explain behavior in plain language without reproducing commands, flags, paths, syntax or copied snippets.
- **Source limits:** A run accepts 1–8 sources. Each source may download up to 2 MB uncompressed, then keeps at most 16,000 characters of narrative text and 8,000 characters of code or CLI artifacts. Downloads that exceed the cap are rejected.
- **Copyright and attribution:** Create original transformative discussions, credit sources and respect author licensing. Do not copy/publish full articles or unlicensed transcripts.
- **Accuracy:** AI scripts require human verification; the design brief exposes assumptions and uncertainty. No automated formal fact-check guarantee.
- **Research on gaps:** The source assessment triggers a required Responses API web-search pass when supplied material is too vague or incomplete. Cited HTTPS research links are saved in `episode.json` and rendered in the episode references; set `RESEARCH_ON_GAPS=false` only when deliberately stopping instead of filling the gaps.
- **Script edits:** Edit the canonical `episode.json`. Changed turns require a new approval and render. Pages rejects stale hashes or inconsistent audio metadata and keeps the previous deployment live until a valid release builds.
- **Transcript format:** Source generation writes JSON `episode.json` using `conversation-v1`: ordered `{speaker, text}` turns with plain spoken text. HTML is a derived publication format generated later by `sd-podcast build-site`.
- **Conversation delivery:** Natural conversational wording is generated in `episode.json`; sparse pause and delivery cues are stored separately in `performance.json` and consumed only by the TTS renderer. The public transcript never exposes provider-specific markup or stage directions.
- **Secrets and prices:** Environment variables only; never check in credentials. AI and storage usage are not free in general.
- **Resumability:** Existing script and cached TTS turns are reused. On a failed upload/build, rerun the appropriate stage; partial changes are not published automatically.
- **Media QA:** ffprobe validates file duration and rejects episodes longer than 20 minutes, but humans should listen to spot pronunciation and pacing issues. Single mixed MP3 currently lacks chapter timings and music.
- **Publication:** Static website preview can be built offline, but actual voice calls, bucket access, Pages deployment and public reachability cannot be verified without live credentials.

## Tests

```bash
pytest -q
sd-podcast build-site
```

## Workflow security checks

`.github/workflows/zizmor.yml` audits the GitHub Actions workflows with [zizmor](https://github.com/zizmorcore/zizmor). It runs on every pull request and on any push that touches `.github/workflows/**` or `.github/actions/**`, so workflow changes anywhere are reviewed for security issues before they reach `main`. Contributors cannot trigger Actions directly; their PR is the trigger.

Contributors who edit workflows can catch the same findings before pushing by enabling the optional hook (requires a local `zizmor`, e.g. `pipx install zizmor`):

```bash
git config core.hooksPath .githooks
```

The hook is skipped when `zizmor` is not installed. Run the audit manually at any time with `zizmor --format plain .github` — zizmor checks `dependabot.yml` as well as the workflow files.

Workflow inputs and event payloads must never be interpolated directly into `run:` scripts. Pass them through `env:` and quote the shell variable — zizmor fails the build on `template-injection` findings otherwise.

### Other free checks

`.github/workflows/security.yml` adds two scans that do not need a paid GitHub plan:

- **`pip-audit`** audits the same hash-locked dependencies production installs. It runs on pull requests, pushes to `main`, weekly on a schedule, and before Pages deploys.
- **`gitleaks`** scans commits for committed credentials. It runs on pull requests and pushes to `main`, and comments on the PR when it finds something. A `GITLEAKS_LICENSE` secret is only needed for organization-owned repositories.

The Actions security check workflow also runs **actionlint** as a second job, which validates workflow syntax and shellchecks every `run:` block.

**Dependabot** keeps dependencies current through `.github/dependabot.yml` (weekly grouped PRs for GitHub Actions and Python packages, each with a 7-day `cooldown` so a freshly published release is not adopted before advisories surface). Alerts and automated security updates must be enabled in **Settings → Code security**; they are free for private repositories. Secret scanning, dependency review and rulesets are not free here — those need GitHub Secret Protection/Code Security on a private repo, or a public repo.

**CodeQL** in `.github/workflows/codeql.yml` runs the Python analysis on every pull request and push to `main`, but uploads results as a workflow artifact (`codeql-sarif-python`) instead of to code scanning, which is a paid feature on private repositories. The number of findings is printed to the job summary. Once code scanning is enabled (or the repo is public), drop `upload: never` and restore `security-events: write` to get them in the Security tab and on the PR.

The Pages workflow only succeeds once Pages is enabled for the repository.

To refresh the CI lockfile, run this with Python 3.12 and `pip-tools==7.5.3`, then review the updated versions and hashes.

```bash
pip-compile --upgrade --extra dev --generate-hashes --allow-unsafe \
  --no-emit-index-url --no-emit-trusted-host \
  --output-file .github/requirements-ci.txt pyproject.toml .github/requirements-ci.in
```

## Project layout

```text
.agents/skills/                 # four reusable, portable Agent Skills
.github/workflows/             # Pages deployment + opt-in episode generation
podcast_pipeline/              # ingestion, LLM, TTS, storage, HTML/RSS, CLI
episodes/<slug>/episode.json    # canonical script, references and publication state
episodes/<slug>/design-brief.json
                                # design brief and grounding metadata
episodes/<slug>/run-report.json  # local cost/usage report (git-ignored)
docs/                           # generated GitHub Pages site (no MP3s)
examples/                       # seed source notes
tests/                          # offline regression tests
```

MIT licensed. AI-generated voice disclosure appears on every episode page.
