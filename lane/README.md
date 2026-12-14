# lane/: the publishing rules, kept in the public repo on purpose

- `allowlist.json` names the only fields the **auto lane** may change: dates, request-log status fields and labeled watch items.
- `validate.py` classifies a proposal as **AUTO**, **GATED** or **REJECT**. It is deterministic; no model is involved.
- `render.py` is the only code that turns `data/site_state.json` into page HTML. The validator re-renders every `<!--auto:KEY-->` region and compares.
- `auto.py` runs the auto lane, and `totp_verify.py` checks the owner's 6-digit code for gated publishes.

The workflows in `.github/workflows/` run these files from this repository's protected `main`. Only the publish deploy key may push to it, and the Claude GitHub App that cloud routines use cannot reach this repository. So no routine can loosen the rules. Changing anything here requires a code-gated publish by the owner.
