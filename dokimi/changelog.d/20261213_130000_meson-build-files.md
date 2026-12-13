### Fixed

- **`repo scan` reads `meson.build`, `meson.options` and `*.c.src` names as paths.** A code span such as `` `meson.build` ``, `` `meson.options` `` or `` `loops.c.src` `` (a NumPy template: a known extension before `.src`) now gives a path claim, where it gave none, as does a brace list of complete filenames such as `{a.c.src,b.h}`. A missing bare build-file name is `unresolved`, as `Makefile` is, and `--fail-on fail` still passes it: failing the gate on a renamed or deleted bare name is tracked in #1729. A word that ends in `.src` alone (`numpy.src`) is still no path.
