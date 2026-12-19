"""Small, immutable RGBA images. Only the window thread owns OpenGL resources."""

from contextlib import suppress
from dataclasses import dataclass
from weakref import ref

from . import safety


@dataclass(eq=False, frozen=True)
class Image:
    width: int
    height: int
    pixels: bytes


class Textures:
    def __init__(self, gl):
        self.gl = gl
        self.handles = {}

    def get(self, image):
        key = ref(image)
        if key not in self.handles:
            try:
                self.handles[key] = self._upload(image)
            except Exception as error:
                # A failed upload should cost one attempt, then use the geometry fallback.
                safety.record('chart texture', error)
                self.handles[key] = None
        return self.handles[key]

    def _upload(self, image):
        gl = self.gl
        if max(image.width, image.height) > gl.glGetIntegerv(gl.GL_MAX_TEXTURE_SIZE):
            return None
        target = gl.GL_TEXTURE_2D
        previous = gl.glGetIntegerv(gl.GL_TEXTURE_BINDING_2D)
        handle = int(gl.glGenTextures(1))
        try:
            gl.glBindTexture(target, handle)
            for param in (gl.GL_TEXTURE_MIN_FILTER, gl.GL_TEXTURE_MAG_FILTER):
                gl.glTexParameteri(target, param, gl.GL_NEAREST)
            for param in (gl.GL_TEXTURE_WRAP_S, gl.GL_TEXTURE_WRAP_T):
                gl.glTexParameteri(target, param, gl.GL_CLAMP_TO_EDGE)
            gl.glTexImage2D(target, 0, gl.GL_RGBA8, image.width, image.height, 0,
                            gl.GL_RGBA, gl.GL_UNSIGNED_BYTE, image.pixels)
            return handle
        except Exception:
            gl.glDeleteTextures([handle])
            raise
        finally:
            gl.glBindTexture(target, previous)

    def collect(self, *, closing=False):
        """Retire replaced sessions and radio charts between frames, with the context current."""
        for key in list(self.handles):
            if closing or key() is None:
                handle = self.handles.pop(key)
                if handle:
                    with suppress(Exception):
                        self.gl.glDeleteTextures([handle])
