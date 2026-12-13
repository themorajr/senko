# Senko: Disclaimer and Acceptable Use Policy

Version 2026-12-13

Senko is an offensive security tool. It runs autonomous AI agents that scan, probe and try to
exploit the systems you point it at, with real attack tools. Used without permission, that is a
crime in most countries. This policy says how Senko may be used. By installing, running or
distributing Senko, or by accepting this policy in the web UI, you agree to it.

## 1. Authorized testing only

You may use Senko only against systems that:

- you own, or
- you have **explicit, written permission** to test from the owner (or someone with authority to
  grant it), covering the targets, the kind of testing and the time window.

Keep that permission on record for every target. A bug bounty program's published rules count as
written permission only for the assets and techniques they allow.

## 2. What you must not do

You must not use Senko, or anything it produces, to:

- access, scan or attack any system, network, account or data without authorization;
- go beyond the scope, time window or techniques the owner agreed to;
- disrupt, degrade or deny service to any system (including load or stress testing you were
  not asked to do), or destroy, alter or encrypt data;
- collect, keep or disclose personal data, credentials or confidential information beyond what
  the engagement needs, or in breach of data protection law (such as Thailand's PDPA or the
  EU GDPR);
- build or spread malware, or attack third parties through the systems you test;
- break any law that applies to you or to the target, such as Thailand's Computer-Related
  Crime Act B.E. 2550 (2007), the US Computer Fraud and Abuse Act or the UK Computer Misuse Act.

## 3. Your responsibilities

- **You are in control.** AI agents make mistakes and can act in ways you did not expect. Set a
  tight Scope and Exclude list, keep the scope guard on, set a budget and watch your runs. You are
  responsible for every request Senko sends on your behalf.
- **Check the findings.** Results can be incomplete or wrong (false positives and false
  negatives). Have a qualified person review them before anyone acts on them or relies on them.
- **Protect what you collect.** Run data, traffic, evidence and reports can hold sensitive
  information about the target. Keep Senko behind an admin password, store the data securely and
  delete it when the engagement ends.
- **Report responsibly.** Give findings to the system owner only, and follow any agreed
  disclosure process.
- **Third-party services.** Senko sends prompts and target data to the LLM provider you
  configure. Make sure your engagement allows that and that you follow the provider's terms.

## 4. Disclaimer of warranty and liability

Senko is provided **"as is", without warranty of any kind**, express or implied, as set out in
sections 7 and 8 of the [Apache License 2.0](LICENSE). In particular:

- The authors, contributors and copyright holders of Senko (Kaolat) and of Strix (OmniSecure Inc.)
  do **not** authorize, endorse or take part in any use of the software, and are **not
  responsible or liable** for any misuse, unauthorized access, damage, data loss, service
  disruption, legal claim or other harm caused by anyone using it.
- Senko does not guarantee that a system is secure, that every vulnerability will be found, or
  that its findings are correct.
- You use Senko entirely at your own risk and agree to bear all responsibility for the results.

If you do not agree with this policy, do not install, run or distribute Senko.

## 5. Redistribution

If you redistribute Senko or a modified version, please keep this file together with the
[LICENSE](LICENSE) and [NOTICE](NOTICE) files (which you must keep under the license). This policy is in addition to the Apache License
2.0 and does not change the license terms; it states the conditions under which the authors
intend the software to be used and the responsibility users take on.

## 6. Reporting misuse or vulnerabilities

To report misuse of Senko, or a security problem in Senko itself, open an issue at
<https://github.com/themorajr/senko/issues> (for a vulnerability, ask for a private contact
first instead of posting details).
