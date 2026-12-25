### Fixed

- **The reader of a trace's `Bash` calls no longer slows down with the square of a line of repeated `$( case `.** Such a line (`echo $( case $( case ...`, also `$( case x in `) is now read in time that grows with its length. What it reads does not change, and there is nothing to do ([#2305](https://github.com/intel/dokimi/issues/2305)).
