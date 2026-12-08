### Fixed

- **`repo scan` reads a code span such as `NPY_INT32/64` as the two names it stands for, not as a path.** A span of a name that ends in digits, a slash and digits was one `path` claim that the tree could not settle (`tried NPY_INT32/64`), and the two names went unchecked. It is now two `identifier` claims, `NPY_INT32` and `NPY_INT64`, each judged as if written alone: `viRngUniformBits32/64` makes no claim, as `viRngUniformBits32` makes none. A span whose part before the slash is a directory (`lib32/64` beside `lib32/`) stays a path, and so do `src/a32` and `x86_64/foo` (#1718).
