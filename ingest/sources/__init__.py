"""One loader per source. Each is a thin `fetch()` over HTTP plus a pure `parse()` -> typed rows.

`parse()` is where every publish-time rule lives, and it's what the tests exercise (synthetic
fixtures, no network, no real data in git).
"""
