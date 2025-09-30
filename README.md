# gtodo

CLI to add tasks to Google Tasks from a todo.txt-style line.

Examples:
uv run gtodo "(A) Pay rent due:2025-10-01 +finance @home"
uv run gtodo "Email Yuan about intro list:Networking due:tomorrow"
uv run gtodo "Write FPGA lab report in:3d +EE @lab list:School"
uv run gtodo "Book haircut next fri @personal"

### Optional: quick alias
Add this to your shell startup file to use `todo`:

**bash**: add to `~/.bashrc`
```bash
echo "alias gtodo='uv run gtodo'" >> ~/.bashrc && source ~/.bashrc

