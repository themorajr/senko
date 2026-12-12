---
name: patch_diff_nday
description: Recover an N-day vulnerability from a vendor fix when the target runs a version just before a security patch and no public proof of concept exists - diff the vulnerable and fixed releases, read the new guards, infer the bug class, and prove it on the target with the least invasive request.
---

# Patch Diff (N-day Recovery)

Use this skill when fingerprinting shows the target runs a component (CMS, plugin,
framework, library, appliance firmware, self-hosted product) at a version older than a
release that fixed a security issue, and the advisory says what was fixed but ships no
working exploit. The patch is the map: whatever guard the vendor added marks the bug.

Pair it with `dependency_cve_scanning` when the component came from source code, and with
`counterevidence` before reporting.

## 1. Pin the versions

- Confirm the running version from more than one signal (version endpoint, asset hashes,
  `generator` tags, changelog files, response headers). A banner alone is weak.
- From the advisory, the changelog or the security tracker, take the last vulnerable and
  the first fixed release. Note the CVE / GHSA id and the affected file or feature if named.
- If the target's version is already at or past the fixed release, stop: a backported fix
  is possible, but you need evidence, not a version guess.

## 2. Get both releases as source

Prefer source over binaries; most web components publish it:

- Git: `git clone --filter=blob:none <repo>` then `git diff v1.4.2 v1.4.3 -- . ':!tests' ':!docs'`,
  or find the fix commit by its advisory reference (`git log --all --grep=<CVE or GHSA>`).
- Packages: `pip download pkg==1.4.2 --no-deps`, `npm pack pkg@1.4.2`, Packagist / RubyGems
  archives, WordPress plugin SVN tags. Unpack each into its own directory and `diff -ruN`.
- Only compiled builds available (Java jars, .NET assemblies, Go or native binaries):
  decompile both with the tools in the sandbox (for example `jadx`, `cfr` or `ilspycmd`
  when installed, check with `which`) and diff the decompiled trees. If no decompiler is
  available, say so and stop rather than guessing.

Follow `third_party_code_review` for everything you download: read before you run, and
never execute release scripts or installers you did not review.

## 3. Find the security change in the noise

Releases mix the fix with refactors and version bumps. Narrow down:

- Drop tests, docs, lockfiles, translations and generated files first.
- Read the commits whose message or linked issue matches the advisory.
- Look for new conditions rather than moved code. Typical added guards and what they mean:

| Added in the fix | Likely bug |
|---|---|
| permission / capability / ownership check before an action | missing authorization (BFLA, IDOR) |
| `realpath`, `basename`, `..` filtering, allow-listed directory | path traversal / file read or write |
| escaping, parameter binding, ORM call replacing string building | SQL / NoSQL / command injection |
| output encoding, sanitizer call, `Content-Type` fix | XSS |
| URL / host allow-list, blocked private ranges, redirect checks | SSRF or open redirect |
| nonce / CSRF token verification | CSRF |
| type check, safe loader (`yaml.safe_load`, no pickle), class allow-list | deserialization / RCE |
| length or count limits, integer bounds | overflow, resource exhaustion |
| constant-time compare, token expiry, signature verification | auth bypass / token forgery |

- A fix can remove the reachable path instead of fixing the root cause; check whether the
  same sink is still reachable another way in the fixed version too, that may be a 0-day.

## 4. Turn the diff into a request

- Trace from the patched function back to an entry point: route, AJAX action, REST
  endpoint, upload handler, parameter name.
- Build the smallest request that crosses the removed guard on the vulnerable version.
  Where possible, first reproduce on a local copy of the vulnerable release (run it in the
  sandbox with its own built-in server or a container if available) so you send a
  confirmed payload to the target once.
- On the target, prove impact with the least invasive effect: read a harmless file or a
  record you own, reflect a marker, time-based or out-of-band confirmation, a version-only
  difference. No destructive writes, no data dumps, no persistence.
- Check the fixed release (or a patched instance) rejects the same request; this rules out
  coincidence.

## 5. Report

The report needs: component and exact version evidence, the advisory id, the fix commit or
diff excerpt showing the added guard, the request and response that prove it on the target
(proxy request ids), and the measured impact. If you could only show it on a local copy and
not on the target, file it as unconfirmed and say why.

## Pitfalls

- Vendors backport fixes without changing the visible version; a vulnerable version string
  is a lead, the request is the proof.
- Diffing across a major refactor buries the fix; pick the two closest releases.
- Do not trust "fixed in" ranges blindly; read the actual diff.
