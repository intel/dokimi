### Fixed

- **`repo security` reads `rm` followed by many words that end in `rm` in linear time.** The `destructive-delete` rule started its flag chain again at the `rm` that ends each word like `-x-rm`, and each start read the flag words after it to the end. A chain that holds no recursive flag is now skipped once, with the `rm` words inside it, and the same lines are found (#1351).
