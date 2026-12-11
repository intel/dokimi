### Fixed

- Plugin delta comparisons refuse a changed expected outcome for the same question.
- Docker task runs attempt container cleanup when startup fails during network setup.
- Artifact cleanup preserves rejections published by a concurrent writer.
- A rejected artifact can be recovered from a unique file when its normal rejection sidecar cannot be written.
