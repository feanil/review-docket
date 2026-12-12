# xterm.js

The terminal emulator that draws Claude sessions beside the list. These files are
copied unchanged from the published npm packages, apart from dropping the last
line of each script, which points at a source map that is not shipped here.

| File | From |
| --- | --- |
| `xterm.js`, `xterm.css`, `LICENSE` | `@xterm/xterm` 6.0.0 (`lib/xterm.js`, `css/xterm.css`) |
| `addon-fit.js`, `LICENSE-addon-fit` | `@xterm/addon-fit` 0.11.0 (`lib/addon-fit.js`) |

To update: `npm pack @xterm/xterm @xterm/addon-fit`, unpack, and copy the same files.
