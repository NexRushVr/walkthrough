"""Open the existing offline three.js viewer from the room tab."""

from imgui_bundle import imgui


def draw(app):
    imgui.text_wrapped('Explore the saved base stations, coverage voxels, blockers, radio hot zones and device paths.')
    if imgui.button('Open 3D view in browser'):
        app.open_report('room3d.html')
    imgui.spacing()
    imgui.separator_text('Room layers')
    data = app.data.room
    imgui.bullet_text(f'Base stations: {len(data["bases"])}')
    imgui.bullet_text(f'Device paths: {len(data["paths"])}')
    imgui.bullet_text(f'Fitted reflection surfaces: {len(data["reflections"]["surfaces"])}')
