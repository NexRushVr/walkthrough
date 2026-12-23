"""On-demand, read-only folder totals using the catalog disk inventory."""

from imgui_bundle import imgui

from walkthrough import catalog, inventory, replay, saved
from . import theme, tips


def _size(folder, cancel):
    try:
        root = catalog.physical_path(folder)
        root.lstat()
    except FileNotFoundError:
        return 0
    total = 0
    for _, size in inventory.files([root]):
        replay.check_cancel(cancel)
        total += size
    return total


def _start(app):
    if app.busy or app.dialog is not None:
        return

    def measure(progress, cancel):
        rows = {}
        folders = [('Recordings', app.recordings), ('Reports', app.reports), ('Saved analyses', saved.location())]
        for index, (name, folder) in enumerate(folders):
            replay.check_cancel(cancel)
            progress('Checking ' + name.lower(), (index + 1) / (len(folders) + 1))
            try:
                rows[name] = _size(folder, cancel)
            except (ValueError, OSError):
                rows[name] = None
        replay.check_cancel(cancel)
        return 'storage', rows

    app._start(measure, keep_result=True, area='background')


def _display(size):
    if size is None:
        return 'Unavailable'
    if size < 1024:
        return f'{size} B'
    for unit in ('KiB', 'MiB', 'GiB', 'TiB'):
        size /= 1024
        if size < 1024 or unit == 'TiB':
            return f'{size:.1f} {unit}'


def draw(app):
    if not tips.header('Storage'):
        return
    tips.text('Check file sizes in the default folders, including subfolders. Links and files kept elsewhere '
              'are skipped. Nothing is deleted.')
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Check storage' if app.storage is None else 'Refresh storage'):
        _start(app)
    imgui.end_disabled()
    if app.storage is not None:
        for name, size in app.storage.items():
            tips.colored(theme.WARN if size is None else theme.ACCENT, f'{name}   /   {_display(size)}')
    imgui.separator()
