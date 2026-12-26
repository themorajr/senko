---
name: variant_search
description: After a finding is confirmed in source code, find every other place in the repository with the same root cause - state the cause, search for its shape, clear each hit by its own control
---

# Variant Search

A confirmed defect is also a search query. The developer who forgot the
ownership check in one handler wrote the other handlers too; the helper that
trusts its caller has more than one caller. Run this once per confirmed root
cause, not once per symptom.

Use it for confirmed findings of medium severity or higher when the source is
available. Skip it for leaks of a single value and for known-CVE dependency
findings.

## 1. State the Root Cause

Re-read the vulnerable code first. The finding is a claim until you have seen
the line.

Write one sentence that names **no file, route or parameter**:

> *<unsafe operation or missing control>* is a vulnerability when *<condition>*.

- Too narrow: "`GET /invoices/:id` does not check the owner."
- Right: "Loading a tenant-owned record by an ID from the request, without
  comparing its tenant to the session's, exposes other tenants' records."

If you cannot write the sentence, you have a symptom. Go back to the code.
If the code shows that the finding is wrong, stop and correct the finding.

## 2. Search for the Shape

Search along each axis that the sentence gives you. Different axes find
different variants:

| Axis | What to look for |
|---|---|
| Same callee | Every caller of the unsafe helper, query builder, client or parser |
| Same sibling group | Other handlers in the router, other resolvers of the type, other jobs on the queue, other subclasses of the base |
| Same value | Every other consumer of the attacker-controlled field, header, claim or stored column |
| Same missing control | Places that should call the guard and do not: list the guarded ones, then subtract |
| Same copy | Duplicated or forked versions of the function in other packages, old API versions, admin and mobile backends |

```bash
# Text first: the callee, by name
rg -n 'findById\(' --glob '!**/*.test.*'

# Then structure: the call without the control around it
sg run --lang ts --pattern '$M.findById($REQ.params.$ID)' --json=stream .
```

A pattern worth running twice is worth an Opengrep rule: write it to
`/workspace/.source-aware/variant-<n>.yaml` and run it over the repository. Check
that the rule **matches the original finding** before you trust what else it finds
or does not find.

Search by meaning as well. A variant often has another name: `getOne` in place
of `findById`, raw SQL in place of the ORM.

## 3. Judge Every Hit on Its Own Path

A hit is a lead, not a finding. For each one, settle:

1. Can a less-trusted party reach it, and with which value?
2. Does any control on **this** path cover it: middleware, the caller, the
   query itself, a database policy? Quote the line.
3. Is the impact the same here? A variant behind an admin login does not
   inherit the original's severity.

| Result | Do this |
|---|---|
| Reachable, no control | A separate finding with its own source, sink, line and severity. Prove it like any other. |
| Control covers it | Not a finding. Note the hit and the control's line. |
| Cannot tell | Leave it open as follow-up work. Do not report it, do not drop it. |

## 4. Report

- File each variant that a developer must fix **in a separate place** as its own
  report, and name the original finding in it.
- Many call sites with **one** fix in a shared helper are one finding: list the
  reachable call sites in it.
- Record coverage for the search: the root-cause sentence, the patterns you
  ran, the number of hits and how each group closed. An empty result is a valid
  result, and the record shows that somebody looked.

## Stop When

- Each axis that fits the root cause has been searched and every hit has a result.
- New hits only repeat a shape that you already cleared.
- A variant turns out to have a **different** root cause: file it by itself, and do
  not start a chain of searches without the lead agent's agreement.
