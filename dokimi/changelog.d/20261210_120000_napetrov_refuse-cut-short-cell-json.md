### Fixed

- A saved matrix cell file, or a run's plan file, that is cut short or nested too deep to read now stops with a named refusal instead of a traceback: recording an awareness cell from a truncated `arms.v1` file reports `<file> is not valid JSON: <reason>` and writes nothing for the cell. The plan file of a run is checked by digest; one that cannot be read is treated as not the run's plan.
