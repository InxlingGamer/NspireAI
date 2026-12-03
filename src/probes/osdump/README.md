# OS memory dump probe

This developer probe dumps OS memory into a file for offline analysis. It helps
locate Nucleus `TCC_Task_Sleep`, which the calculator page uses to pace its loop,
when adding support for a new OS version.

Normal users never need this probe. It is separate from the NspireAI page and
is not part of normal app or bridge startup.

Analyze an existing dump with:

```text
bridge\.venv\Scripts\python.exe scripts/analyze-osdump.py <osid> <dump-file>
```

The analyzer checks the candidate against known neighbouring OS functions and
instruction patterns. Its current symbol maps cover OS IDs 46 (6.2.0.333 CAS)
and 49 (6.4.0.74 CAS); a new OS needs verified reference symbols first.
Only verified addresses for the exact OS version may be used by the page.
Never infer an address from a nearby version's offset alone.
