### Fixed

- **`repo scan` reads `meson.build`, `meson.options` and `*.c.src` names as paths.** A code span such as `` `meson.build` ``, `` `meson.options` `` or `` `loops.c.src` `` (a NumPy template: a known extension before `.src`) now gives a path claim, where it gave none, so a renamed or deleted build file the guidance names no longer passes. A missing bare build-file name is `unresolved`, as `Makefile` is. A word that ends in `.src` alone (`numpy.src`) is still no path.
