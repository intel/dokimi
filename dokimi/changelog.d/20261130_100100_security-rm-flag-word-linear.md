### Fixed

- **`repo security` reads a long flag word after `rm` in linear time.** The `destructive-delete` rule gave back the letters of a word like `-rrr...r1` one by one to look for the blank that ends a recursive flag. It now takes the word whole after a look for its `r`, and finds the same lines (#1350).
