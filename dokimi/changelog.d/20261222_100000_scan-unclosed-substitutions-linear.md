### Fixed

- **`repo scan` no longer stalls on a skill line with many unclosed `$(`.** Such a line (`echo $( $( $( ...`, also with a `case` in each) took seconds at a few thousand openers and four times longer at each doubling; it is now read once. Findings do not change, and there is nothing to do ([#1830](https://github.com/intel/dokimi/issues/1830)).
