# Architecture Decision Records (ADRs)

This directory contains Architecture Decision Records (ADRs) for the Cel.ai project.
ADRs document significant technical decisions, their context, and consequences.

## ADR Workflow

### Numbering

ADRs use zero-padded 4-digit numbering: `NNNN-short-kebab-title.md`

Examples:
- `0001-message-routing-architecture.md`
- `0002-pluggable-agent-engine.md`

### Statuses

| Status | Description |
|--------|-------------|
| `Proposed` | Under discussion, not yet accepted |
| `Accepted` | Approved and to be implemented |
| `Deprecated` | No longer applicable |
| `Superseded by ADR-NNNN` | Replaced by a newer decision |

### Template

```markdown
# ADR-NNNN: Title

- **Status:** Proposed | Accepted | Deprecated | Superseded by ADR-NNNN
- **Date:** YYYY-MM-DD
- **Authors:** @username

## Context and Problem Statement

What is the issue that motivates this decision?

## Decision

What is the change that we are proposing?

## Consequences

What are the trade-offs and results of this decision?
```

### Process

1. Copy the template to a new file following the naming convention
2. Fill in the sections with technical context and reasoning
3. Submit a PR with status `Proposed`
4. After review and consensus, update status to `Accepted`
5. Implement the decision and reference the ADR in related PRs

## Index

| ADR | Title | Status | Date |
|-----|-------|--------|------|
| [ADR-0001](0001-message-routing-architecture.md) | Message Routing Architecture | Accepted | 2026-12-21 |
