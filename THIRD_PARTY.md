# Third-party materials

The Apache License 2.0 in LICENSE covers the original Prism Trader software. The project does not grant rights to third-party libraries, market data, filings, news, exchange marks or external services. Review each provider’s terms before publishing data or selling access. This includes historical samples, reports and research records.

## Dependencies

Python dependencies are resolved in uv.lock. NautilusTrader is distributed under LGPL-3.0-or-later. Check the installed package notices for DuckDB, Longbridge, MCP, pandas and PyArrow. Mobile JavaScript dependencies are locked in mobile/app/package-lock.json, including Expo, React and React Native. Native builds also resolve Android and Apple dependencies. Keep the applicable notices and review the resolved native dependency set before distributing a release.

## Collecting notices

For each candidate, compare the installed distributions with the lock files and collect their LICENSE, LICENCE, COPYING and NOTICE files. Keep a list of missing texts for manual review. For example, the Windows Python 3.12 Longbridge 5.7.0 wheel inspected during acceptance contained no standalone license file. Verify the applicable terms with the provider before redistribution. Check the JavaScript packages separately from the native Gradle and CocoaPods dependency sets. A package manifest's license field alone does not supply the full notices.

## Assets and references

The dashboard and mobile app use the Prism project icon. The legacy coast photo and Caveat font have been retired from current distributions pending provenance review. Earlier Git history may still contain them. PrismQuant is acknowledged in README.md as a research reference.

## Review before release

Verify contributor rights, third-party notices and redistribution permissions for the files in each release. Do not assume this summary replaces upstream license texts or grants market data redistribution rights.
