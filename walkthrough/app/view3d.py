"""Open the local room viewer with one useful set of layers."""

from . import tips


def draw(app):
    data = app.data.room
    paths = data['path_ids']
    selected = app.map_device
    index = paths.index(selected) if selected in paths else -1
    tips.text('Start with one tracker. You can turn individual layers on or off in the 3D view.')
    if selected is not None:
        tips.text(f'Selected tracker   {selected}')
        if index < 0 or selected in data['empty_paths']:
            tips.text('Path unavailable for this tracker. No fresh positions were recorded.')
    for key, title, description in (
            ('movement', 'My movement', 'Follow one path through the room.'),
            ('problems', 'Tracking problems', 'Look for gaps in the path and possible obstructions. '
             'Gaps alone cannot confirm tracking loss.'),
            ('coverage', 'Base station coverage', 'Compare areas of strong and limited light for one station.')):
        if tips.button(title):
            suffix = '' if selected is None else f'-{index}' if index >= 0 else '-missing'
            app.open_report(f'room3d.html#{key}{suffix}')
            app.wake()
        tips.text(description)
    if tips.header('Details   /   Room layers'):
        tips.text(f"Base stations   {len(data['bases'])}")
        tips.text(f"Device paths   {data['path_count']}")
        tips.text(f"Fitted reflection surfaces   {data['reflections']['surface_count']}")
