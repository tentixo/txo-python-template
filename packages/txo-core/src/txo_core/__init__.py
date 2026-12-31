"""txo-core — TXO shared foundation code (ADR-PS002).

Lives as a uv workspace member so it can be lifted to its own repository unchanged.
Its home for improvements is the repository txo-python-template (the skeleton); a repo started from the
skeleton holds a copy until txo-core is promoted to an installed package.
Rules it implements: ADR-B001..B011 (adr-foundation-python) and adr-foundation-python-setup.

Modules: errors · paths · context · config · logs · files · http · auth · wait · parallel · runner.

It knows no protocol's or downstream system's special rules: those are sidecars in the skeleton (`sidecars/`),
copied into the repo that needs one.

Two promises every module keeps (ADR-PS005):
- it raises; it never exits the process and never prints — only `runner` maps errors to exit codes;
- it takes every behavioural value from configuration; it carries no configuration defaults.
"""

__version__ = "0.5.0"
