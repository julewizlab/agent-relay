# Contributing

Use Python 3.11+ and the standard library. The live service targets macOS. Test in an isolated prefix with synthetic data. Never use an existing installation for automated tests.

```sh
python3 -B -m unittest discover -v
python3 -I -B examples/offline_check.py --rounds 3
```

If Ruff is available, run `ruff check .` and `ruff format --check .`. CI runs offline tests only. Keep local verification and live provider acceptance separate. Describe changed behavior, test coverage and remaining limitations. Include a regression case for duplicate delivery or recovery changes.

Do not include credentials, active addresses, private prompts, host-specific paths, runtime databases, vendor clients or personal screenshots. Follow [the security guide](SECURITY.md) for sensitive reports.
