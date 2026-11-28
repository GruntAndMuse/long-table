# Rehearsal suites

End-to-end rehearsals for The Long Table. Each suite runs against a **running
instance** (test data only — suites create their own holders and characters) and
prints PASS/FAIL per check:

```sh
LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
    python3 rehearsal.py http://127.0.0.1:8000
```

Run them in number order against a fresh database: `rehearsal.py` (the door:
accounts, tokens, freeze, TOTP), `rehearsal-api.py` (the porch light and the lean
move door), then `rehearsal1.py` … `rehearsal14.py` (chess module, picks, votes,
inbox, holder transfer, and the rest of the settled feature set).
`rehearsal15.py` runs standalone on its own fresh database: it proves a vote
closes the moment every eligible ballot is in. The suites use only the Python
standard library unless noted in their headers.

`farkle/` holds the Farkle module suites — the build-session set
(`rehearsal15.py` HTTP play, `rehearsal16.py` engine, `rehearsal17.py` the
module on/off switch) and the merged-build set (`rehearsal18.py` HTTP play,
`rehearsal19.py` engine, `rehearsal20.py` the module switch,
`rehearsal21.py` the holder Farkle view, `rehearsal22.py` holder Farkle
navigation) — the rules contract they rehearse against (`FARKLE-RULES.md`),
and the original build-session runner scripts — see `farkle/README.md`.
