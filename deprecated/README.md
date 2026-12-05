# Deprecated Extensions

Extensions from this collection that Open WebUI has since made redundant with native
features. They are kept here for existing installs and are no longer developed.

## Contents

| Folder | Status | Why it is deprecated |
| --- | --- | --- |
| [`open-webui-inline-visualizer/`](open-webui-inline-visualizer/README.md) | Deprecated | Open WebUI ships native inline visualizations: the **Visualizations** built-in tool (since **v0.13.4**) draws interactive charts, diagrams and explainers straight into the chat. It is off by default and enabled per model under *Builtin Tools*. |

## Still installable and uninstallable

Deprecation does not break anything. Each folder remains self-contained with its own
installer, tests and license, so an existing install keeps working. Deprecated
extensions are still wired into the collection uninstaller: `uninstall.py` at the
repository root lists them via its `EXTENSION_DIRS` mapping, detects what is installed
on your instance, and removes them with `python uninstall.py` like any other extension.

Run each project's own tests from the repository root, the same way as the active extensions:

```sh
(cd deprecated/open-webui-inline-visualizer && ./run_tests.sh)
```