# BaxBench (vendored, unmodified)

These files are copied byte for byte from BaxBench, https://github.com/logic-star-ai/baxbench, at commit
`de885cd93d561682e203a5a0d57c33b08aac6f5e`, under its MIT License (`LICENSE`, copyright 2025 SRI Lab, LogicStar.ai).
Only the files the test harness imports are included:

| File | Used for |
| --- | --- |
| `src/scenarios/secret_storage.py` | the SecretStorage scenario: its OpenAPI spec, functional test and four security tests |
| `src/scenarios/base.py` | the scenario and app-instance classes and the prompt builder |
| `src/env/base.py`, `src/env/python.py` | the Python/Flask environment: Dockerfile, pinned requirements, process checks |
| `src/exploits.py` | the shared exploit helpers (the password search in the database, among others) |
| `src/cwes.py` | the CWE table |
| `src/prompts.py` | read as text only, for BaxBench's system prompt (tests/test_prompts.py); not imported |

BaxBench: Vero, M. et al. (2025), "BaxBench: Can LLMs Generate Correct and Secure Backends?"
How this study runs them, and the few things it changes around them (never inside them), is listed at the top of
`study/harness.py`.
