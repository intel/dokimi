### Fixed

- **A trace's `Bash` call with a `$(` and a double quote nested hundreds of levels deep no longer ends in a `RecursionError` traceback.** Lines that repeat `"$( `, `` `"$( ``, `"${x:-$( `, `$( "` or `$(echo "` are now read like shallower ones. What the reader reads on other lines does not change, and there is nothing to do ([#2306](https://github.com/intel/dokimi/issues/2306)).
- **The reader of a trace's `Bash` calls no longer slows down with the square of a line of repeated `$( case `.** Such a line (`echo $( case $( case ...`, also `$( case x in `) is now read in time that grows with its length. What it reads does not change, and there is nothing to do ([#2305](https://github.com/intel/dokimi/issues/2305)).
