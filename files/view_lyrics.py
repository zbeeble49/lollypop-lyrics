# Copyright (c) 2014-2021 Cedric Bellegarde <cedric.bellegarde@adishatz.org>
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.

from gi.repository import Gtk, Gdk, GLib, Pango, PangoCairo

import cairo
from colorsys import rgb_to_hsv, hsv_to_rgb
from sys import byteorder
from math import cos, pi, sin
from time import monotonic
from gettext import gettext as _

from lollypop.view import View
from lollypop.define import App, ViewType, StorageType, Repeat
from lollypop.define import ArtBehaviour
from lollypop.utils import get_network_available
from lollypop.objects_track import Track
from lollypop.helper_lyrics import LyricsHelper
from lollypop.helper_ask import get_ask_uri
from lollypop.helper_signals import SignalsHelper, signals_map
from lollypop.database_lyrics import LyricsSource


_CSS = b"""
.lyrics-am, .lyrics-am label {
    color: white;
}
.lyrics-am .lyrics-title {
    font-weight: bold;
    font-size: 110%;
}
.lyrics-am .lyrics-subtitle {
    font-weight: bold;
    opacity: 0.65;
}
.lyrics-am .lyrics-cover {
    box-shadow: 0 8px 18px alpha(black, 0.40);
    border-radius: 6px;
}
.lyrics-am button {
    color: white;
    background: none;
    border: none;
    box-shadow: none;
    text-shadow: none;
    -gtk-icon-shadow: none;
    border-radius: 999px;
    padding: 6px;
}
.lyrics-am button:hover {
    background-color: alpha(white, 0.12);
}
.lyrics-am button:checked {
    background-color: alpha(white, 0.22);
}
.lyrics-am button.lyrics-small {
    padding: 4px;
}
.lyrics-am button:disabled {
    opacity: 0.4;
}
.lyrics-am scale trough {
    background-color: alpha(white, 0.25);
    border: none;
    min-height: 4px;
    border-radius: 2px;
}
.lyrics-am scale highlight {
    background-color: white;
    border: none;
    border-radius: 2px;
}
.lyrics-am scale slider {
    background: white;
    border: none;
    box-shadow: none;
    min-width: 12px;
    min-height: 12px;
    margin: -5px;
}
"""
# Progress and volume bars, coloured like inactive lyrics
# ("background" also resets images set by some GTK themes)
_SCALE_CSS = """
scale highlight { background: %(color)s; }
scale slider { background: %(color)s; }
scale trough { background: alpha(%(color)s, 0.3); }
"""
_css_loaded = False


def _load_css():
    global _css_loaded
    if _css_loaded:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(_CSS)
    # Same priority as Lollypop application.css, loaded later: wins ties
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_USER)
    _css_loaded = True


def _ease_out_cubic(t):
    return 1 - (1 - t) ** 3


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def _luminance(color):
    """
        WCAG relative luminance
        @param color as (r, g, b) floats
    """
    (r, g, b) = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                 for c in color]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


class LyricsBackground(Gtk.DrawingArea):
    """
        Slowly drifting gradient built from album artwork colours
    """

    __GRID = 6          # Artwork reduced to GRID x GRID colours
    __FADE_S = 1.2      # Crossfade between tracks
    __FPS = 10
    __DOWNSCALE = 12    # Drawn at 1/12 size then upscaled (it is a blur)
    __CONTRAST = 2.8    # Inactive text / background contrast ratio
    __MAX_LIGHT = 0.55  # Lighter text would look like the white active line

    def __init__(self):
        Gtk.DrawingArea.__init__(self)
        self.__layers = []   # [(surface, start time)]
        self.__timeout_id = None
        self.__t0 = monotonic()
        self.__cache = None
        self.__text_color = None    # (left, (r, g, b)) for current cache
        self.rendered_callback = None   # f() after colours changed
        self.__rendered_idle_id = None
        self.connect("draw", self.__on_draw)
        self.connect("map", self.__on_map)
        self.connect("unmap", self.__on_unmap)

    def set_artwork(self, surface):
        """
            Set artwork used for colours
            @param surface as cairo.Surface/None
        """
        grid = cairo.ImageSurface(cairo.FORMAT_RGB24, self.__GRID, self.__GRID)
        ctx = cairo.Context(grid)
        if surface is None:
            # Neutral dark fallback
            pattern = cairo.LinearGradient(0, 0, self.__GRID, self.__GRID)
            pattern.add_color_stop_rgb(0, 0.20, 0.16, 0.28)
            pattern.add_color_stop_rgb(1, 0.08, 0.10, 0.16)
            ctx.set_source(pattern)
        else:
            if isinstance(surface, cairo.ImageSurface):
                width = surface.get_width() or 1
                height = surface.get_height() or 1
                ctx.scale(self.__GRID / width, self.__GRID / height)
            ctx.set_source_surface(surface, 0, 0)
            ctx.get_source().set_filter(cairo.FILTER_GOOD)
        ctx.paint()
        if surface is not None:
            self.__colorize(grid, surface)
        self.__layers = [layer for layer in self.__layers[-1:]]
        self.__layers.append((grid, monotonic()))
        self.__cache = None
        self.queue_draw()
        if len(self.__layers) > 1:
            self.__start_fade()

    def get_text_color(self, left):
        """
            Colour for inactive text: top left corner colour, made lighter
            (or darker on bright artwork) until readable
            @param left as float: text area start, fraction of width
            @return (r, g, b) floats/None if not drawn yet
        """
        if self.__cache is None:
            return None
        if self.__text_color is None or self.__text_color[0] != left:
            self.__text_color = (left, self.__compute_text_color(left))
        return self.__text_color[1]

    def __compute_text_color(self, left):
        pixels = self.__read_pixels(self.__cache)
        width = self.__cache.get_width()
        area = [_luminance(pixel) for (i, pixel) in enumerate(pixels)
                if i % width >= left * width]
        back = sum(area) / len(area) + 0.05
        corner = pixels[0]
        current = _luminance(corner) + 0.05
        if max(current, back) / min(current, back) >= self.__CONTRAST:
            return corner
        (h, sat, val) = rgb_to_hsv(*corner)
        # Hue of nearly black colours is noise
        sat *= _clamp(val / 0.2, 0, 1)
        lighter = back * self.__CONTRAST <= self.__MAX_LIGHT
        target = back * self.__CONTRAST if lighter\
            else back / self.__CONTRAST
        (low, high) = (0.0, 1.0)
        for _i in range(12):
            t = (low + high) / 2
            if lighter:
                color = hsv_to_rgb(h, sat * (1 - t * t), val + (1 - val) * t)
                enough = _luminance(color) + 0.05 >= target
            else:
                color = hsv_to_rgb(h, sat, val * (1 - t))
                enough = _luminance(color) + 0.05 <= target
            (low, high) = (low, t) if enough else (t, high)
        return color

    def __read_pixels(self, surface):
        """
            @param surface as cairo.ImageSurface (RGB24)
            @return [(r, g, b)] floats
        """
        surface.flush()
        data = surface.get_data()
        stride = surface.get_stride()
        pixels = []
        for y in range(surface.get_height()):
            for x in range(surface.get_width()):
                i = y * stride + x * 4
                # Native endian xRGB: little endian = B, G, R, x
                if byteorder == "little":
                    (b, g, r) = (data[i], data[i + 1], data[i + 2])
                else:
                    (r, g, b) = (data[i + 1], data[i + 2], data[i + 3])
                pixels.append((r / 255, g / 255, b / 255))
        return pixels

    def __colorize(self, grid, surface):
        """
            Apple-like wash: pull colours toward the artwork's most vivid
            colour and boost saturation, keep it dark enough for text
            @param grid as cairo.ImageSurface
            @param surface as cairo.Surface (artwork)
        """
        sample = cairo.ImageSurface(cairo.FORMAT_RGB24, 16, 16)
        ctx = cairo.Context(sample)
        if isinstance(surface, cairo.ImageSurface):
            ctx.scale(16 / (surface.get_width() or 1),
                      16 / (surface.get_height() or 1))
        ctx.set_source_surface(surface, 0, 0)
        ctx.get_source().set_filter(cairo.FILTER_GOOD)
        ctx.paint()
        total = 0.0
        vivid = [0.0, 0.0, 0.0]
        for (r, g, b) in self.__read_pixels(sample):
            (_h, sat, val) = rgb_to_hsv(r, g, b)
            weight = sat * sat * val
            total += weight
            vivid = [vivid[0] + r * weight, vivid[1] + g * weight,
                     vivid[2] + b * weight]
        strength = _clamp(total / 256 * 6, 0, 1)
        if total > 0:
            vivid = [c / total for c in vivid]
        stride = grid.get_stride()
        data = grid.get_data()
        for (index, (r, g, b)) in enumerate(self.__read_pixels(grid)):
            (_h, sat, _v) = rgb_to_hsv(r, g, b)
            t = (1 - sat) * 0.6 * strength
            (r, g, b) = (r + (vivid[0] - r) * t, g + (vivid[1] - g) * t,
                         b + (vivid[2] - b) * t)
            (h, sat, val) = rgb_to_hsv(r, g, b)
            # Stretch brightness so the artwork's light/dark areas show
            val = _clamp((val - 0.45) * 1.6 + 0.45, 0.05, 1) * 0.8
            (r, g, b) = hsv_to_rgb(h, min(1, sat * 1.4),
                                   _clamp(val, 0.06, 0.75))
            x = index % self.__GRID
            y = index // self.__GRID
            i = y * stride + x * 4
            values = (int(b * 255), int(g * 255), int(r * 255))\
                if byteorder == "little" else\
                (int(r * 255), int(g * 255), int(b * 255))
            offset = 0 if byteorder == "little" else 1
            for (k, value) in enumerate(values):
                data[i + offset + k] = value
        grid.mark_dirty()

    def __on_map(self, widget):
        # Static: only animate while crossfading to a new artwork
        if len(self.__layers) > 1:
            self.__start_fade()

    def __on_unmap(self, widget):
        if self.__timeout_id is not None:
            GLib.source_remove(self.__timeout_id)
            self.__timeout_id = None
        if self.__rendered_idle_id is not None:
            GLib.source_remove(self.__rendered_idle_id)
            self.__rendered_idle_id = None
            self.__cache = None     # Render (and notify) again on map

    def __start_fade(self):
        if self.__timeout_id is None and self.get_mapped():
            self.__timeout_id = GLib.timeout_add(1000 // self.__FPS,
                                                 self.__on_timeout)

    def __on_timeout(self):
        self.__cache = None
        self.queue_draw()
        if len(self.__layers) <= 1:
            self.__timeout_id = None
            return False
        return True

    def __on_rendered(self):
        self.__rendered_idle_id = None
        self.rendered_callback()
        return False

    def __paint_grid(self, cr, grid, width, height, t, alpha):
        """
            Paint two rotating, upscaled copies of the colour grid
        """
        size = max(width, height) * 1.8
        for (speed, phase, layer_alpha, flip) in ((0.05, 0, 1.0, 1),
                                                  (-0.035, 2.0, 0.55, -1)):
            cr.save()
            cr.translate(width / 2 + cos(t * 0.07 + phase) * width * 0.08,
                         height / 2 + sin(t * 0.05 + phase) * height * 0.08)
            cr.rotate(t * speed + phase)
            cr.scale(flip * size / self.__GRID, size / self.__GRID)
            cr.translate(-self.__GRID / 2, -self.__GRID / 2)
            cr.set_source_surface(grid, 0, 0)
            pattern = cr.get_source()
            pattern.set_filter(cairo.FILTER_BILINEAR)
            pattern.set_extend(cairo.EXTEND_PAD)
            cr.paint_with_alpha(alpha * layer_alpha)
            cr.restore()

    def __render(self, width, height):
        """
            Render a small frame, upscaled on draw
        """
        now = monotonic()
        t = 0   # Static gradient (animation was too costly on slow machines)
        surface = cairo.ImageSurface(cairo.FORMAT_RGB24, width, height)
        cr = cairo.Context(surface)
        cr.set_source_rgb(0.06, 0.06, 0.07)
        cr.paint()
        for (i, (grid, start)) in enumerate(self.__layers):
            alpha = 1.0 if i == 0 else\
                _clamp((now - start) / self.__FADE_S, 0, 1)
            self.__paint_grid(cr, grid, width, height, t, alpha)
            if i > 0 and alpha >= 1:
                self.__layers = self.__layers[i:]
                break
        # Keep white text readable on light artwork
        cr.set_source_rgba(0, 0, 0, 0.32)
        cr.paint()
        return surface

    def __on_draw(self, widget, cr):
        width = max(1, widget.get_allocated_width())
        height = max(1, widget.get_allocated_height())
        small_w = max(8, width // self.__DOWNSCALE)
        small_h = max(8, height // self.__DOWNSCALE)
        if self.__cache is None or self.__cache.get_width() != small_w or\
                self.__cache.get_height() != small_h:
            self.__cache = self.__render(small_w, small_h)
            self.__text_color = None
            # Restyling widgets while drawing is not allowed: use idle
            if self.rendered_callback and self.__rendered_idle_id is None:
                self.__rendered_idle_id = GLib.idle_add(self.__on_rendered)
        cr.scale(width / small_w, height / small_h)
        cr.set_source_surface(self.__cache, 0, 0)
        pattern = cr.get_source()
        pattern.set_filter(cairo.FILTER_BILINEAR)
        pattern.set_extend(cairo.EXTEND_PAD)
        cr.paint()
        return True


class _Line:
    """
        One lyrics line as laid out on the canvas
    """
    __slots__ = ("time", "text", "layout", "y", "height", "width",
                 "big", "big_height", "big_width")

    def __init__(self, time, text):
        self.time = time
        self.text = text
        self.layout = None
        self.y = self.height = self.width = 0
        self.big = None     # Larger layout used while active
        self.big_height = self.big_width = 0


class LyricsCanvas(Gtk.DrawingArea):
    """
        Draws synced lyrics:
        - active line white, other lines in inactive_color() (no blur)
        - active line held in the upper third, eased scroll on change
        - interlude dots, click to seek, manual scroll pauses auto-scroll
    """

    __ANCHOR = 0.36         # Active line top, fraction of height
    __POLL_MS = 100
    __LEAD_MS = 200         # Highlight slightly ahead (~ poll interval)
    __SCROLL_MS = 450
    __FADE_MS = 300         # White <-> inactive crossfade on line change
    __MAX_FPS = 30          # Cap redraws while animating (cheap on CPU)
    __USER_PAUSE_S = 3
    __ACTIVE_SCALE = 1.12   # Active line font size factor
    __WHITE = (1.0, 1.0, 1.0)
    __GRAY = (0.42, 0.42, 0.42)     # Inactive lines fallback

    def __init__(self):
        Gtk.DrawingArea.__init__(self)
        self.set_can_focus(False)
        self.add_events(Gdk.EventMask.SCROLL_MASK |
                        Gdk.EventMask.SMOOTH_SCROLL_MASK |
                        Gdk.EventMask.POINTER_MOTION_MASK |
                        Gdk.EventMask.LEAVE_NOTIFY_MASK |
                        Gdk.EventMask.BUTTON_PRESS_MASK |
                        Gdk.EventMask.BUTTON_RELEASE_MASK)
        self.__lines = []
        self.__synced = False
        self.__current = -1
        self.__scroll = 0.0             # Displayed scroll value
        self.__anim = None              # (start ms, from, to)
        self.__previous = -1            # Line fading from white to inactive
        self.__fade_start = None        # ms
        self.__last_draw = 0.0          # ms
        self.__browsing = False
        self.__user_timeout_id = None
        self.__hover = -1
        self.__layout_width = -1
        self.__font_size = 32
        self.__content_height = 0
        self.__text_width = 50
        self.__big_desc = None
        self.offset = 0             # ms, positive = lyrics shown earlier
        self.menu_callback = None   # f(event) on right click
        self.inactive_color = None  # f() -> (r, g, b)/None, None = gray
        self.max_font_size = 24
        self.__tick_id = None
        self.__poll_id = None
        self.connect("draw", self.__on_draw)
        self.connect("size-allocate", self.__on_size_allocate)
        self.connect("scroll-event", self.__on_scroll_event)
        self.connect("motion-notify-event", self.__on_motion)
        self.connect("leave-notify-event", self.__on_leave)
        self.connect("button-release-event", self.__on_button_release)
        self.connect("map", self.__on_map)
        self.connect("unmap", self.__on_unmap)

    def set_lines(self, lines, synced):
        """
            Set lyrics
            @param lines as [(int, str)] (time ignored if not synced)
            @param synced as bool
        """
        self.__synced = synced
        self.__lines = []
        if synced and lines and lines[0][0] > 4000 and lines[0][1].strip():
            lines = [(0, "")] + list(lines)
        for (i, (time, text)) in enumerate(lines):
            text = text.strip()
            if synced and not text:
                next_time = lines[i + 1][0] if i + 1 < len(lines) else None
                # Empty markers shorter than 4s are not real interludes
                if next_time is None or next_time - time < 4000:
                    continue
            elif not synced and not text:
                text = " "
            self.__lines.append(_Line(time, text))
        self.__current = -1
        self.__browsing = False
        self.__anim = None
        self.__scroll = 0.0
        self.__layout_width = -1
        self.__relayout()
        self.__update(animate=False)
        self.__start()
        self.queue_draw()

    def clear(self):
        """
            Remove lyrics
        """
        self.__stop()
        self.__lines = []
        self.queue_draw()

    def resync(self):
        """
            Stop browsing, jump back to the active line
        """
        self.__end_browsing()

    @property
    def synced(self):
        return self.__synced

############
# PRIVATE  #
############
    def __start(self):
        if self.__poll_id is None and self.__synced and self.get_mapped():
            self.__poll_id = GLib.timeout_add(self.__POLL_MS, self.__poll)

    def __stop(self):
        if self.__poll_id is not None:
            GLib.source_remove(self.__poll_id)
            self.__poll_id = None
        if self.__tick_id is not None:
            self.remove_tick_callback(self.__tick_id)
            self.__tick_id = None
        if self.__user_timeout_id is not None:
            GLib.source_remove(self.__user_timeout_id)
            self.__user_timeout_id = None
        self.__anim = None

    def __on_map(self, widget):
        if self.__lines:
            self.__update(animate=False)
            self.__start()

    def __on_unmap(self, widget):
        self.__stop()

    def __get_font(self):
        """
            Heavy UI font scaled to canvas width
        """
        width = self.get_allocated_width()
        self.__font_size = int(_clamp(width * 0.029, 11,
                                      self.max_font_size))
        if not self.__synced:
            self.__font_size = int(self.__font_size * 0.8)
        desc = self.get_style_context().get_font(
            Gtk.StateFlags.NORMAL).copy()
        desc.set_weight(Pango.Weight.HEAVY if self.__synced
                        else Pango.Weight.BOLD)
        desc.set_absolute_size(self.__font_size * Pango.SCALE)
        return desc

    def __get_margins(self):
        width = self.get_allocated_width()
        return (int(_clamp(width * 0.06, 16, 48)),
                int(_clamp(width * 0.10, 16, 80)))

    def __relayout(self):
        """
            Create Pango layouts for current width
        """
        width = self.get_allocated_width()
        if width <= 1 or width == self.__layout_width:
            return
        self.__layout_width = width
        desc = self.__get_font()
        self.__big_desc = desc.copy()
        self.__big_desc.set_absolute_size(
            int(self.__font_size * self.__ACTIVE_SCALE) * Pango.SCALE)
        (left, right) = self.__get_margins()
        text_width = max(50, width - left - right)
        self.__text_width = text_width
        for line in self.__lines:
            line.big = None
            if line.text:
                layout = self.create_pango_layout(line.text)
                layout.set_font_description(desc)
                layout.set_width(text_width * Pango.SCALE)
                layout.set_wrap(Pango.WrapMode.WORD_CHAR)
                (_ink, logical) = layout.get_pixel_extents()
                line.layout = layout
                line.width = logical.width
                line.height = logical.height
            else:
                line.layout = None
                line.width = self.__font_size * 2.5
                line.height = self.__font_size
        self.__reposition()

    def __get_big(self, line):
        """
            Get larger layout for active line (created on demand)
            @param line as _Line
            @return Pango.Layout
        """
        if line.big is None:
            layout = self.create_pango_layout(line.text)
            layout.set_font_description(self.__big_desc)
            layout.set_width(self.__text_width * Pango.SCALE)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            (_ink, logical) = layout.get_pixel_extents()
            line.big = layout
            line.big_width = logical.width
            line.big_height = logical.height
        return line.big

    def __is_big(self, index):
        return self.__synced and index == self.__current and\
            0 <= index < len(self.__lines) and\
            bool(self.__lines[index].text)

    def __get_height(self, index):
        line = self.__lines[index]
        if self.__is_big(index):
            self.__get_big(line)
            return line.big_height
        return line.height

    def __get_width(self, index):
        line = self.__lines[index]
        if self.__is_big(index):
            self.__get_big(line)
            return line.big_width
        return line.width

    def __reposition(self):
        """
            Compute line positions (active line is taller)
        """
        gap = int(self.__font_size * (1.1 if self.__synced else 0.35))
        y = 0
        for (i, line) in enumerate(self.__lines):
            line.y = y
            y += self.__get_height(i) + gap
        self.__content_height = y

    def __get_top(self):
        """
            Screen position of scroll origin
        """
        height = self.get_allocated_height()
        if self.__synced:
            return height * self.__ANCHOR
        return height * 0.12

    def __get_index(self, position):
        index = -1
        for (i, line) in enumerate(self.__lines):
            if line.time <= position:
                index = i
            else:
                break
        return index

    def __max_scroll(self):
        return max(0, self.__content_height - self.__font_size * 2)

    def __update(self, animate=True):
        """
            Update active line and scroll target
            @param animate as bool
        """
        if not self.__lines or not self.__synced:
            return
        index = self.__get_index(App().player.position + self.__LEAD_MS +
                                 self.offset)
        if index == self.__current:
            return
        self.__previous = self.__current
        self.__current = index
        if animate and self.get_mapped():
            self.__fade_start = monotonic() * 1000
            self.__ensure_tick()
        else:
            self.__fade_start = None
        self.__reposition()
        if not self.__browsing:
            self.__scroll_to(self.__lines[max(0, index)].y, animate)
        self.queue_draw()

    def __scroll_to(self, target, animate):
        if not animate or not self.get_mapped():
            self.__anim = None
            self.__scroll = target
            self.queue_draw()
            return
        self.__anim = (monotonic() * 1000, self.__scroll, target)
        self.__ensure_tick()

    def __is_interlude(self):
        return self.__synced and 0 <= self.__current < len(self.__lines)\
            and not self.__lines[self.__current].text

    def __ensure_tick(self):
        if self.__tick_id is None and self.get_mapped():
            self.__tick_id = self.add_tick_callback(self.__on_tick)

    def __poll(self):
        if not self.__lines or not self.__synced:
            self.__poll_id = None
            return False
        self.__update()
        if self.__is_interlude():
            self.queue_draw()   # Dots at poll rate, no frame clock
        return True

    def __get_fade(self):
        """
            Crossfade progress for current/previous line colours
            @return float 0..1
        """
        if self.__fade_start is None:
            return 1.0
        t = _clamp((monotonic() * 1000 - self.__fade_start) /
                   self.__FADE_MS, 0, 1)
        return _ease_out_cubic(t)

    def __on_tick(self, widget, frame_clock):
        now = monotonic() * 1000
        busy = False
        if self.__anim is not None:
            (start, origin, target) = self.__anim
            t = _clamp((now - start) / self.__SCROLL_MS, 0, 1)
            self.__scroll = origin + (target - origin) * _ease_out_cubic(t)
            if t >= 1:
                self.__anim = None
            else:
                busy = True
        if self.__fade_start is not None:
            if now - self.__fade_start >= self.__FADE_MS:
                self.__fade_start = None
            else:
                busy = True
        # Throttle: skip frames above MAX_FPS, always draw the last one
        if not busy or now - self.__last_draw >= 1000 / self.__MAX_FPS - 2:
            self.__last_draw = now
            self.queue_draw()
        if not busy:
            self.__tick_id = None
        return busy

    def __draw_interlude(self, cr, index, line, x, y, color):
        radius = self.__font_size * 0.16
        progress = 0.0
        breathe = 1.0
        if index == self.__current and self.__synced:
            position = App().player.position + self.offset
            end = self.__lines[index + 1].time\
                if index + 1 < len(self.__lines) else line.time + 4000
            progress = _clamp((position - line.time) /
                              max(1, end - line.time), 0, 1)
            breathe = 1 + 0.12 * sin(position / 350)
        for k in range(3):
            fill = _clamp(progress * 3 - k, 0, 1)
            cr.set_source_rgba(*color, 0.45 + 0.55 * fill)
            cr.arc(x + radius + k * radius * 3.2, y + line.height / 2,
                   radius * breathe, 0, 2 * pi)
            cr.fill()

    def __on_draw(self, widget, cr):
        if not self.__lines:
            return False
        self.__relayout()
        height = widget.get_allocated_height()
        (left, _right) = self.__get_margins()
        top = self.__get_top()
        fade = self.__get_fade()
        inactive = self.inactive_color() if self.inactive_color else None
        if inactive is None:
            inactive = self.__GRAY
        for (i, line) in enumerate(self.__lines):
            y = top + line.y - self.__scroll
            line_height = self.__get_height(i)
            if y > height or y + line_height < 0:
                continue
            if i == self.__hover and self.__synced:
                cr.set_source_rgba(1, 1, 1, 0.08)
                pad = self.__font_size * 0.3
                self.__rounded_rect(cr, left - pad, y - pad,
                                    self.__get_width(i) + 2 * pad,
                                    line_height + 2 * pad, pad)
                cr.fill()
            if not self.__synced:
                color = self.__WHITE
            elif i == self.__current:
                color = self.__mix(inactive, self.__WHITE, fade)
            elif i == self.__previous and fade < 1:
                color = self.__mix(self.__WHITE, inactive, fade)
            else:
                color = inactive
            if not line.text:
                self.__draw_interlude(cr, i, line, left, y, color)
            else:
                cr.set_source_rgb(*color)
                cr.move_to(left, y)
                PangoCairo.show_layout(
                    cr, self.__get_big(line) if self.__is_big(i)
                    else line.layout)
        return True

    def __mix(self, a, b, t):
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t,
                a[2] + (b[2] - a[2]) * t)

    def __rounded_rect(self, cr, x, y, w, h, r):
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, pi / 2)
        cr.arc(x + r, y + h - r, r, pi / 2, pi)
        cr.arc(x + r, y + r, r, pi, 3 * pi / 2)
        cr.close_path()

    def __on_size_allocate(self, widget, allocation):
        if self.__lines:
            self.__relayout()
            if not self.__browsing and self.__synced:
                self.__scroll_to(self.__lines[max(0, self.__current)].y,
                                 False)
            self.queue_draw()

    def get_text_at(self, y):
        """
            Get lyrics line at position
            @param y as float
            @return str, empty if none
        """
        index = self.__line_at(y)
        return "" if index == -1 else self.__lines[index].text.strip()

    def __line_at(self, y):
        top = self.__get_top()
        gap = self.__font_size * 0.4
        for (i, line) in enumerate(self.__lines):
            line_y = top + line.y - self.__scroll
            if line_y - gap <= y < line_y + self.__get_height(i) + gap:
                return i
        return -1

    def __on_motion(self, widget, event):
        hover = self.__line_at(event.y)
        if hover != self.__hover:
            self.__hover = hover
            window = self.get_window()
            if window is not None:
                cursor = Gdk.Cursor.new_from_name(
                    self.get_display(),
                    "pointer" if hover != -1 and self.__synced else "default")
                window.set_cursor(cursor)
            self.queue_draw()

    def __on_leave(self, widget, event):
        if self.__hover != -1:
            self.__hover = -1
            self.queue_draw()

    def __on_button_release(self, widget, event):
        if event.button == 3 and self.menu_callback is not None:
            self.menu_callback(event)
            return True
        if event.button != 1 or not self.__synced:
            return False
        index = self.__line_at(event.y)
        if index == -1:
            return False
        App().player.seek(max(0, self.__lines[index].time - self.offset))
        self.__end_browsing()
        return True

    def __on_scroll_event(self, widget, event):
        if not self.__lines:
            return False
        (smooth, dx, dy) = event.get_scroll_deltas()
        if not smooth:
            if event.direction == Gdk.ScrollDirection.UP:
                dy = -1
            elif event.direction == Gdk.ScrollDirection.DOWN:
                dy = 1
            else:
                return False
        self.__anim = None
        self.__scroll = _clamp(self.__scroll + dy * 60,
                               -self.__get_top() * 0.5, self.__max_scroll())
        self.queue_draw()
        if self.__synced:
            self.__browsing = True
            if self.__user_timeout_id is not None:
                GLib.source_remove(self.__user_timeout_id)
            self.__user_timeout_id = GLib.timeout_add_seconds(
                self.__USER_PAUSE_S, self.__on_user_timeout)
        return True

    def __on_user_timeout(self):
        self.__user_timeout_id = None
        self.__end_browsing()
        return False

    def __end_browsing(self):
        if self.__user_timeout_id is not None:
            GLib.source_remove(self.__user_timeout_id)
            self.__user_timeout_id = None
        if not self.__synced or not self.__lines:
            return
        self.__browsing = False
        self.__current = -2     # Force re-target with animation
        self.__update()


class PlayerPanel(Gtk.Box, SignalsHelper):
    """
        Artwork, title, progress, transport and volume (left side)
    """

    @signals_map
    def __init__(self):
        Gtk.Box.__init__(self, orientation=Gtk.Orientation.VERTICAL,
                         spacing=14)
        from lollypop.widgets_player_progress import ProgressPlayerWidget
        from lollypop.widgets_player_artwork import ArtworkPlayerWidget
        self.set_valign(Gtk.Align.CENTER)
        self.set_halign(Gtk.Align.CENTER)
        self.__art_size = 0
        self.__artwork = ArtworkPlayerWidget(ArtBehaviour.CACHE |
                                             ArtBehaviour.CROP_SQUARE |
                                             ArtBehaviour.ROUNDED_BORDER)
        self.__artwork.get_style_context().add_class("lyrics-cover")
        self.__artwork.show()
        self.__artwork.set_margin_bottom(10)
        # Title row
        self.__title = Gtk.Label.new()
        self.__title.set_xalign(0)
        self.__title.set_ellipsize(Pango.EllipsizeMode.END)
        self.__title.get_style_context().add_class("lyrics-title")
        self.__title.show()
        self.__subtitle = Gtk.Label.new()
        self.__subtitle.set_xalign(0)
        self.__subtitle.set_ellipsize(Pango.EllipsizeMode.END)
        self.__subtitle.get_style_context().add_class("lyrics-subtitle")
        self.__subtitle.show()
        labels = Gtk.Box.new(Gtk.Orientation.VERTICAL, 2)
        labels.set_hexpand(True)
        labels.pack_start(self.__title, False, False, 0)
        labels.pack_start(self.__subtitle, False, False, 0)
        labels.show()
        self.check_button = Gtk.Button.new_from_icon_name(
            "view-refresh-symbolic", Gtk.IconSize.BUTTON)
        self.check_button.set_tooltip_text(_("Check lyrics again"))
        self.check_button.set_valign(Gtk.Align.CENTER)
        self.check_button.get_style_context().add_class("lyrics-small")
        self.check_button.set_sensitive(False)
        self.check_button.show()
        title_row = Gtk.Box.new(Gtk.Orientation.HORIZONTAL, 8)
        title_row.pack_start(labels, True, True, 0)
        self.ask_button = Gtk.Button.new_from_icon_name(
            "dialog-question-symbolic", Gtk.IconSize.BUTTON)
        self.ask_button.set_tooltip_text("Ask Mammouth AI about this song")
        self.ask_button.set_valign(Gtk.Align.CENTER)
        self.ask_button.get_style_context().add_class("lyrics-small")
        self.ask_button.set_sensitive(False)
        self.ask_button.show()
        title_row.pack_start(self.ask_button, False, False, 0)
        title_row.pack_start(self.check_button, False, False, 0)
        title_row.show()
        # Progress
        self.__progress = ProgressPlayerWidget(True)
        self.__progress.show()
        # Transport
        self.__shuffle = self.__toggle("media-playlist-shuffle-symbolic",
                                       _("Shuffle"), self.__on_shuffle)
        self.__prev = self.__button("media-skip-backward-symbolic",
                                    Gtk.IconSize.LARGE_TOOLBAR,
                                    lambda b: App().player.prev())
        self.__play = self.__button("media-playback-start-symbolic",
                                    Gtk.IconSize.DND,
                                    lambda b: App().player.play_pause())
        self.__next = self.__button("media-skip-forward-symbolic",
                                    Gtk.IconSize.LARGE_TOOLBAR,
                                    lambda b: App().player.next())
        self.__repeat = self.__toggle("media-playlist-repeat-symbolic",
                                      _("Repeat"), self.__on_repeat)
        transport = Gtk.Box.new(Gtk.Orientation.HORIZONTAL, 18)
        transport.set_halign(Gtk.Align.CENTER)
        for button in (self.__shuffle, self.__prev, self.__play,
                       self.__next, self.__repeat):
            button.set_valign(Gtk.Align.CENTER)
            transport.pack_start(button, False, False, 0)
        transport.show()
        # Volume
        self.__volume = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 1, 0.01)
        self.__volume.set_draw_value(False)
        self.__volume.set_hexpand(True)
        self.__volume_handler = self.__volume.connect(
            "value-changed", self.__on_volume_changed)
        self.__volume.show()
        volume_icon = Gtk.Image.new_from_icon_name(
            "audio-volume-medium-symbolic", Gtk.IconSize.MENU)
        volume_icon.show()
        volume_row = Gtk.Box.new(Gtk.Orientation.HORIZONTAL, 8)
        volume_row.pack_start(volume_icon, False, False, 0)
        volume_row.pack_start(self.__volume, True, True, 0)
        volume_row.show()

        self.pack_start(self.__artwork, False, False, 0)
        self.pack_start(title_row, False, False, 0)
        self.pack_start(self.__progress, False, False, 0)
        self.pack_start(transport, False, False, 0)
        self.pack_start(volume_row, False, False, 0)
        self.__updating = False
        # Scales only: a screen wide provider would restyle the whole app
        self.__scale_color = None
        self.__scale_provider = Gtk.CssProvider()
        scales = [child for child in self.__progress.get_children()
                  if isinstance(child, Gtk.Scale)]
        for scale in scales + [self.__volume]:
            scale.get_style_context().add_provider(
                self.__scale_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
        return [
            (App().player, "current-changed", "_on_current_changed"),
            (App().player, "status-changed", "_on_status_changed"),
            (App().player, "volume-changed", "_on_volume_changed"),
            (App().settings, "changed::shuffle", "_on_settings_changed"),
            (App().settings, "changed::repeat", "_on_settings_changed"),
        ]

    def set_scale_color(self, color):
        """
            Set progress and volume bars colour
            @param color as (r, g, b) floats/None
        """
        if color is None:
            return
        css_color = "rgb(%d,%d,%d)" % tuple(round(c * 255) for c in color)
        if css_color != self.__scale_color:
            self.__scale_color = css_color
            self.__scale_provider.load_from_data(
                (_SCALE_CSS % {"color": css_color}).encode())

    def set_art_size(self, size):
        """
            Resize panel for available space
            @param size as int
        """
        size = int(size)
        if abs(size - self.__art_size) < 24:
            return
        self.__art_size = size
        self.set_size_request(size, -1)
        self.__artwork.set_art_size(size, size)
        self.__artwork.update(True)
        self.queue_resize()

    def update(self):
        track = App().player.current_track
        if track.id is not None:
            self.__title.set_text(track.name)
            artists = ", ".join(track.artists)
            self.__subtitle.set_text("%s — %s" % (artists, track.album.name)
                                     if artists else track.album.name)
            if self.__art_size:
                self.__artwork.update()
        else:
            self.__title.set_text("")
            self.__subtitle.set_text("")
        self.__progress.update()
        self._on_status_changed(App().player)
        self._on_volume_changed(App().player)
        self._on_settings_changed(App().settings, None)

    def _on_current_changed(self, player):
        self.update()

    def _on_status_changed(self, player):
        icon = "media-playback-pause-symbolic" if player.is_playing\
            else "media-playback-start-symbolic"
        self.__play.get_image().set_from_icon_name(icon, Gtk.IconSize.DND)
        self.__progress.update_position()

    def _on_volume_changed(self, player):
        self.__volume.handler_block(self.__volume_handler)
        self.__volume.set_value(player.volume)
        self.__volume.handler_unblock(self.__volume_handler)

    def _on_settings_changed(self, settings, key):
        self.__updating = True
        self.__shuffle.set_active(App().settings.get_value("shuffle"))
        repeat = App().settings.get_enum("repeat")
        self.__repeat.set_active(repeat != Repeat.NONE)
        self.__repeat.get_image().set_from_icon_name(
            "media-playlist-repeat-song-symbolic" if repeat == Repeat.TRACK
            else "media-playlist-repeat-symbolic", Gtk.IconSize.BUTTON)
        self.__updating = False

    def __button(self, icon, size, callback):
        button = Gtk.Button.new()
        button.set_image(Gtk.Image.new_from_icon_name(icon, size))
        button.connect("clicked", callback)
        button.show()
        return button

    def __toggle(self, icon, tooltip, callback):
        button = Gtk.ToggleButton.new()
        button.set_image(Gtk.Image.new_from_icon_name(icon,
                                                      Gtk.IconSize.BUTTON))
        button.set_tooltip_text(tooltip)
        button.get_style_context().add_class("lyrics-small")
        button.connect("toggled", callback)
        button.show()
        return button

    def __on_shuffle(self, button):
        if not self.__updating:
            App().settings.set_value("shuffle",
                                     GLib.Variant("b", button.get_active()))

    def __on_repeat(self, button):
        if self.__updating:
            return
        repeat = App().settings.get_enum("repeat")
        if repeat == Repeat.NONE:
            repeat = Repeat.ALL
        elif repeat == Repeat.ALL:
            repeat = Repeat.TRACK
        else:
            repeat = Repeat.NONE
        App().settings.set_enum("repeat", repeat)

    def __on_volume_changed(self, scale):
        App().player.set_volume(scale.get_value())


class LyricsView(View, SignalsHelper):
    """
        Apple Music like lyrics: artwork gradient background, player panel
        on the left, synced lyrics canvas on the right
    """

    __PANEL_MIN_WIDTH = 820   # Below: lyrics only

    @signals_map
    def __init__(self, view_type, fullscreen=False):
        """
            Init view
            @param view_type as ViewType (scrolling handled internally)
            @param fullscreen as bool: larger text and artwork
        """
        View.__init__(self, StorageType.COLLECTION, ViewType.DEFAULT)
        _load_css()
        self.__track = None
        self.__background_album_id = None
        self.__allocation = (0, 0)
        self.__layout_idle_id = None
        self._empty_message = _("No track playing")
        self._empty_icon_name = "view-dual-symbolic"
        self.get_style_context().add_class("lyrics-am")

        self.__background = LyricsBackground()
        self.__background.show()
        self.__panel = PlayerPanel()
        self.__panel.check_button.connect("clicked", self.__on_retry_clicked)
        self.__panel.ask_button.connect("clicked", self.__on_ask, None)
        self.__fullscreen = fullscreen
        self.__canvas = LyricsCanvas()
        self.__max_art_size = 520
        if fullscreen:
            self.__canvas.max_font_size = 64
            self.__max_art_size = 1200
        self.__canvas.menu_callback = self.__on_canvas_menu
        self.__canvas.inactive_color = self.__get_inactive_color
        self.__background.rendered_callback = self.__on_background_rendered
        self.__canvas.set_hexpand(True)
        self.__canvas.set_vexpand(True)
        self.__canvas.show()

        status = Gtk.Box.new(Gtk.Orientation.VERTICAL, 12)
        status.set_valign(Gtk.Align.CENTER)
        status.set_halign(Gtk.Align.CENTER)
        self.__status_label = Gtk.Label.new()
        self.__status_label.set_line_wrap(True)
        self.__status_label.set_justify(Gtk.Justification.CENTER)
        self.__status_label.get_style_context().add_class("lyrics-title")
        self.__status_label.show()
        self.__retry_button = Gtk.Button.new_with_label(_("Search again"))
        self.__retry_button.set_halign(Gtk.Align.CENTER)
        self.__retry_button.connect("clicked", self.__on_retry_clicked)
        status.pack_start(self.__status_label, False, False, 0)
        status.pack_start(self.__retry_button, False, False, 0)
        status.show()

        self.__stack = Gtk.Stack.new()
        self.__stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.__stack.set_transition_duration(250)
        self.__stack.add_named(self.__canvas, "lyrics")
        self.__stack.add_named(status, "status")
        self.__stack.show()

        self.__panel_box = Gtk.Box.new(Gtk.Orientation.VERTICAL, 0)
        self.__panel_box.pack_start(self.__panel, True, True, 0)
        self.__panel_box.set_hexpand(True)
        self.__panel.show()
        self.__panel_box.show()
        hbox = Gtk.Box.new(Gtk.Orientation.HORIZONTAL, 0)
        hbox.set_homogeneous(True)
        hbox.pack_start(self.__panel_box, True, True, 0)
        hbox.pack_start(self.__stack, True, True, 0)
        hbox.show()

        overlay = Gtk.Overlay.new()
        overlay.add(self.__background)
        overlay.add_overlay(hbox)
        overlay.set_hexpand(True)
        overlay.set_vexpand(True)
        overlay.connect("size-allocate", self.__on_overlay_size_allocate)
        overlay.show()
        self.add_widget(overlay)
        self.__lyrics_helper = LyricsHelper()
        return [
            (App().player, "current-changed", "_on_current_changed"),
            (App().player, "seeked", "_on_seeked"),
            (App().album_art, "album-artwork-changed",
             "_on_album_artwork_changed"),
        ]

    def populate(self, track):
        """
            Set lyrics
            @param track as Track
        """
        sensitive = isinstance(track, Track) and track.id is not None
        self.__panel.check_button.set_sensitive(sensitive)
        self.__panel.ask_button.set_sensitive(sensitive)
        self.__panel.update()
        self.__track = track
        self.__update_background()
        self.__canvas.clear()
        if track is None or track.id is None:
            self.__show_status(_("No track playing"))
            return
        if not isinstance(track, Track):
            self.__show_status(_("No lyrics found ") + "😓")
            return
        self.__show_status(_("Loading…"))
        self.__lyrics_helper.load(track, self.__on_lyrics_loaded)

    @property
    def args(self):
        return None

##############
# PROTECTED  #
##############
    def _on_unmap(self, widget):
        self.__lyrics_helper.cancel()
        View._on_unmap(self, widget)

    def _on_current_changed(self, player):
        self.populate(App().player.current_track)

    def _on_seeked(self, player, position):
        self.__canvas.resync()

    def _on_album_artwork_changed(self, art, album_id):
        if self.__track is not None and self.__track.album.id == album_id:
            self.__background_album_id = None
            self.__update_background()

############
# PRIVATE  #
############
    def __update_background(self):
        track = App().player.current_track
        if track.id is None:
            self.__background.set_artwork(None)
            self.__background_album_id = None
            return
        if track.album.id == self.__background_album_id:
            return
        self.__background_album_id = track.album.id
        App().art_helper.set_album_artwork(
            track.album, 64, 64, 1,
            ArtBehaviour.CACHE | ArtBehaviour.CROP_SQUARE,
            self.__background.set_artwork)

    def __on_background_rendered(self):
        # Panel is only visible next to the lyrics: same area as them
        self.__panel.set_scale_color(self.__background.get_text_color(0.5))

    def __get_inactive_color(self):
        # Lyrics use the right half when the panel is visible
        left = 0.5 if self.__panel_box.get_visible() else 0
        return self.__background.get_text_color(left)

    def __on_overlay_size_allocate(self, overlay, allocation):
        """
            Size requests changed during size-allocate are ignored by GTK3
            until the next resize: apply them from an idle callback
        """
        self.__allocation = (allocation.width, allocation.height)
        if self.__layout_idle_id is None:
            self.__layout_idle_id = GLib.idle_add(self.__update_layout)

    def __update_layout(self):
        self.__layout_idle_id = None
        if self.destroyed:
            return False
        (width, height) = self.__allocation
        show_panel = width >= self.__PANEL_MIN_WIDTH
        if show_panel != self.__panel_box.get_visible():
            self.__panel_box.set_visible(show_panel)
        if show_panel:
            size = min(width / 2 * 0.62, height * 0.46)
            self.__panel.set_art_size(_clamp(size, 180,
                                             self.__max_art_size))
        return False

    def __show_status(self, text, retry=False):
        self.__status_label.set_text(text)
        self.__retry_button.set_visible(retry)
        self.__stack.set_visible_child_name("status")

    def __show_lyrics(self, lines, synced):
        self.__canvas.offset = self.__lyrics_helper.offset if synced else 0
        self.__canvas.set_lines(lines, synced)
        self.__stack.set_visible_child_name("lyrics")

    def __on_lyrics_loaded(self, track):
        if self.__track is None or track.id != self.__track.id:
            return
        helper = self.__lyrics_helper
        if helper.source == LyricsSource.USER:
            self.__panel.check_button.set_sensitive(False)
        if helper.available:
            self.__show_lyrics(helper.lines, True)
        elif helper.plain and helper.source != LyricsSource.NONE:
            self.__show_lyrics([(0, l) for l in helper.plain.splitlines()],
                               False)
        elif helper.source is None and not get_network_available():
            self.__show_status(
                _("Network unavailable or disabled in settings"), True)
        else:
            self.__show_status(_("No lyrics found ") + "😓", True)

    def __on_canvas_menu(self, event):
        """
            Right click menu: ask AI, timing offset, search again
            @param event as Gdk.EventButton
        """
        if self.__track is None or self.__track.id is None:
            return
        menu = Gtk.Menu.new()
        line = self.__canvas.get_text_at(event.y)
        if line:
            item = Gtk.MenuItem.new_with_label(
                "Ask Mammouth AI about this line")
            item.connect("activate", self.__on_ask, line)
            menu.append(item)
        item = Gtk.MenuItem.new_with_label("Ask Mammouth AI about this song")
        item.connect("activate", self.__on_ask, None)
        menu.append(item)
        menu.append(Gtk.SeparatorMenuItem.new())
        offset = self.__lyrics_helper.offset
        if self.__canvas.synced:
            for (label, delta) in ((_("Show lyrics earlier (0.25 s)"), 250),
                                   (_("Show lyrics later (0.25 s)"), -250)):
                item = Gtk.MenuItem.new_with_label(label)
                item.connect("activate", self.__on_offset_activate, delta)
                menu.append(item)
            item = Gtk.MenuItem.new_with_label(
                _("Reset timing (now %+.2f s)") % (offset / 1000))
            item.set_sensitive(offset != 0)
            item.connect("activate", self.__on_offset_activate, None)
            menu.append(item)
            menu.append(Gtk.SeparatorMenuItem.new())
        item = Gtk.MenuItem.new_with_label(_("Search lyrics again"))
        # Lyrics saved by user are never replaced
        item.set_sensitive(self.__lyrics_helper.source != LyricsSource.USER)
        item.connect("activate",
                     lambda i: self.__on_retry_clicked(None))
        menu.append(item)
        menu.show_all()
        menu.attach_to_widget(self.__canvas, None)
        menu.popup_at_pointer(event)

    def __on_ask(self, widget, line):
        """
            Ask AI in browser
            @param widget as Gtk.Widget
            @param line as str/None (None = whole song)
        """
        track = self.__track
        if track is None or track.id is None:
            return
        uri = get_ask_uri(track.name, track.artists, track.album.name, line)
        Gtk.show_uri_on_window(App().window, uri, Gdk.CURRENT_TIME)
        if self.__fullscreen:
            # Browser would open behind this window
            self.get_toplevel().destroy()

    def __on_offset_activate(self, item, delta):
        """
            Change timing offset for current track
            @param item as Gtk.MenuItem
            @param delta as int/None (None = reset)
        """
        offset = 0 if delta is None else self.__lyrics_helper.offset + delta
        self.__lyrics_helper.set_offset(self.__track, offset)
        self.__canvas.offset = offset
        self.__canvas.resync()

    def __on_retry_clicked(self, button):
        if self.__track is not None and self.__track.id is not None:
            self.__show_status(_("Loading…"))
            self.__lyrics_helper.recheck(self.__track,
                                         self.__on_lyrics_loaded)
