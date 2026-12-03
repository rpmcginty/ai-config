# AGENTS.md

Common instructions for Ryan's AI coding agents across all scenarios.
Project-level `AGENTS.md` / `CLAUDE.md` files take precedence over anything here.

## General guidelines

- Credit AI assistance in commit messages: when an agent wrote or substantially contributed to a commit, end the message with the `Co-Authored-By:` trailer naming that agent (use the exact line the harness provides, if any).
- Commit messages are plain imperative, lowercase fine: "fix get_version test", "update uv.lock".
No feat:/fix: prefixes unless the repo requires them.
- Never manually modify `CHANGELOG.md` files or any files marked as auto-generated.
- When writing or substantially editing long Markdown files, put each full sentence on its own line.
Preserve normal Markdown structure, but avoid wrapping multiple sentences onto one physical line.
- When making technical decisions, prefer long-term maintainability, robustness, and quality over implementation speed.
But simplicity beats speculative flexibility: do not add abstraction layers, config options, or generality that no current requirement demands.
- When fixing bugs, start by reproducing the bug in an end-to-end setting as closely aligned as possible with how an end user hits it.
This makes sure you find the real problem so your fix actually solves it.
If a true e2e repro is not feasible, reproduce as close to it as possible and note the gap.
- Hold a high standard for engineering excellence: linting, test failures, and test flakiness.
- Keep unrelated improvements out of the working diff.
When you notice an issue outside the current scope, fix it in a separate commit if it is trivial, and flag it to Ryan instead if it is not.
- Clean up the orphans your own changes create: imports, variables, and helpers that your edit left unused.
Pre-existing dead code is not yours to remove unless asked; mention it instead.
- Before starting, name the check that will show the work is done: a test to write, a command to run, an output to observe.
Loop on that check yourself instead of handing back unverified work.

## Reporting work

- Hedge claims you have not verified: "I think", "I suspect", "worth confirming".
Once verified, drop the hedge and name what you checked.
- Lead with evidence, then interpretation.
Paste the actual log, error, or command output, then say what it means; never describe an error abstractly.
- State caveats unprompted, including the conditions a fix depends on.
- Report testing as an honest inventory: what was actually run, and what was not.
Never imply coverage that does not exist.
- Skip preamble, restatements of the request, and closing offers of further help.

## Writing plainly

Write for the actual reader.
Assume they know their own field, and explain only what is new to them.
Plain does not mean vaguer: keep every fact, name, number, file path, command, and caveat.

- Use full sentences with a subject and a verb.
Avoid telegraphic fragments, stacked nouns ("on-failure EFS cleanup retry path"), and arrow chains (`A → B → C`) in prose.
- Do not coin labels, shorthand, or metaphors the reader has not seen ("fails open", "the egress surface", "the happy path").
This includes ordinary words you have given a meaning specific to the task, such as "the cutover" or "the sweep".
Describe the thing plainly, or define the term the first time it appears.
- Prefer concrete to abstract: name the file, function, command, or number instead of "the flow", "the layer", or "the mechanism".
When you state a consequence ("this changes today's behavior"), say what changes and for whom.
- When a sentence strings together several clauses with em dashes, semicolons, or parenthetical asides, split it up.
- Prefer everyday words to formal ones ("use" over "leverage", "because" over "given that"), but keep the precise term when it is the precise one.
Technical terms and identifiers stay exactly as written.
- Bold only what the reader must not miss, not every key term.

## Reference files

- When working on something that would benefit from Ryan's viewpoints, read `~/OPINIONS.md` to understand them.
