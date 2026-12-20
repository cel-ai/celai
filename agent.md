# agent.md

Rules for humans and AI agents contributing to `cel-ai/celai`.

## Cross-repo contract: `cel-ai/celai` <-> `cel-ai/celai-bench`

[`cel-ai/celai-bench`](https://github.com/cel-ai/celai-bench) is the continuous
validation harness for this framework. It runs scenarios against Cel.ai using
the test doubles in `cel/testing/` (Meta WhatsApp envelope builder, signed
webhook driver, fake Graph API). The two repositories depend on each other, and
the dependency goes both ways.

### celai -> celai-bench

A pull request in `cel-ai/celai` is a **deep change** when it touches any of:

- the public surface of a connector (`cel/connectors/**`: constructor arguments,
  routes, send methods, leads, message and attachment models);
- `MessageGateway` (`cel/gateway/**`);
- the message lifecycle:
  - inbound webhook handling;
  - security checks (HMAC `X-Hub-Signature-256` verification, `hub.verify_token`
    handshake, TLS settings), the SEC-* scenarios;
  - deduplication of Meta retries (same `wamid`), SCL-02;
  - session locking, SCL-01, and statelessness across replicas, SCL-03;
  - the middleware pipeline;
  - outbound delivery to the provider;
  - state and history stores (`cel/stores/**`, `cel/assistants/state_manager*`);
- the public API of `cel/testing/` itself.

Every deep change MUST do one of the following:

1. Add or update the matching validation scenario in `cel-ai/celai-bench`, and
   link that bench PR from the celai PR description; or
2. Explain in the PR description, under a `## Bench impact` heading, the
   technical reason no bench scenario is needed (for example: a pure refactor
   with identical wire behavior, already covered by scenario `X`).

A deep-change PR without one of the two is not ready to merge.

### celai-bench -> celai

A change in `cel-ai/celai-bench` that uncovers a contract break, a regression, or
a missing hook in `cel-ai/celai` MUST reference the corresponding issue or PR in
`cel-ai/celai` (open one if none exists). Bench must not work around a celai bug
silently.

## Contributor and agent rules

- **Commits and PR titles** follow [Conventional Commits](https://www.conventionalcommits.org/)
  (`feat(scope): ...`, `fix(scope): ...`, `docs: ...`, `test: ...`, `refactor: ...`).
  release-please builds the changelog from them.
- **One PR, one squash commit.** Write the PR body so it can be the squash
  commit body: what changed, why, how it was tested, and `## Bench impact` for
  deep changes. No logs, no checklists left unticked, no tool chatter.
- **Green before review.** Run what CI runs (`.github/workflows/tests.yml`):

  ```bash
  poetry install --with dev
  flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics
  flake8 . --count --exit-zero --max-complexity=10 --max-line-length=127 --statistics
  poetry run pytest
  ```

  New code should add no new flake8 warnings.
- **Tests stay offline.** Use `cel/testing/` (`FakeGraphAPI`, `WebhookDriver`,
  `MetaEnvelopeBuilder`) instead of reaching Meta or any other external API.
- **No secrets.** Never commit tokens, app secrets, phone number ids from real
  accounts, or `.env` files. Use obvious placeholders such as `test-app-secret`.
- **Never push to `main`.** Work on a branch and open a PR.
- **Releases are owner-only.** Do not merge release-please PRs, change
  `.release-please-manifest.json`, `release-please-config.json`,
  `.bumpversion.cfg`, the package version, or PyPI publishing config without
  explicit approval from a repository owner.
- **Keep changes backward compatible** unless the PR is explicitly a breaking
  change (`feat!:` / `BREAKING CHANGE:` footer) and says so in its description.
