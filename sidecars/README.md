# Sidecars

A sidecar is one file for one special case, kept outside `txo-core` on purpose.

- **Nothing imports a sidecar.** A repo that needs one copies that file into its own `src/<your_app>/`. From
  then on it is that repo's code.
- **The core stays free of special cases.** No protocol's rules, no downstream system's formats.
- **A sidecar is tested here**, with the skeleton's tests, so it is known to work with the current `txo-core`.
- **Each file starts with its own instructions**: how to use it, why it is not in the core, what is in it.

| Sidecar | For | Holds |
|---|---|---|
| `odata.py` | an OData API — Business Central, Dynamics 365, SharePoint, SAP | a `$filter` with values quoted correctly · the query encoded as OData servers read it · paging by `@odata.nextLink` · the `$metadata` document and its collections |

## Adding a sidecar

When a second repo needs the same special thing, and it does not belong in the core (it serves one protocol,
one system or one file format): put the file here with its instructions at the top and its tests in
`tests/test_sidecar_<name>.py`. It may import `txo-core` and the standard library, nothing else.
