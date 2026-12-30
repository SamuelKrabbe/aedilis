# For AI agents

To use Aedilis on a PC, run `aedilis guide` first, or `./aedilis.sh guide` from this folder. It has the rules and the order of work.

To change Aedilis itself:

- `core/` and the command line never import GTK. Only the standard library, GTK 4 and libadwaita are used.
- Nothing runs before a click or a command, and nothing is deleted without being listed first.
- Checks run side by side, one lane per `lane` of a task. Tasks that read or write the same place share a lane.
- Every text goes through `_()`. After changing one, run `tools/translations.sh`, fill in `po/*.po`, and run it again.
- Every sign and bar without a text beside it gets a name for screen readers with `say()`. Plain `update_property` drops what `_()` makes. A sign beside a text that says the same is a `sign()`.
- Run `tools/tests.sh`, and `tools/suite-debian.sh` for the oldest supported versions.
- The app runs from the folder it was installed from, which can be this one. Never leave it broken: work in a copy, and bring back what passed the tests.
