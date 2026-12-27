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

from gi.repository import Gtk, Gdk, GLib

from gettext import gettext as _

from lollypop.define import App, ViewType
from lollypop.view_lyrics import LyricsView


class FullScreenLyrics(Gtk.Window):
    """
        Lyrics view in a fullscreen window
        Same interface as lollypop.fullscreen.FullScreen
    """

    __IDLE_MS = 3000    # Hide pointer and close button after this time

    def __init__(self):
        """
            Init window
        """
        Gtk.Window.__init__(self)
        self.__idle_id = None
        self.__pointer = None

    def delayed_init(self):
        """
            Delay real init to get App().window == self
        """
        self.get_style_context().add_class("black")
        self.set_title("Lollypop")
        self.set_application(App())
        self.set_decorated(False)
        self.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
        self.__view = LyricsView(ViewType.DEFAULT, True)
        self.__view.show()
        self.__close_button = Gtk.Button.new_from_icon_name(
            "window-close-symbolic", Gtk.IconSize.LARGE_TOOLBAR)
        self.__close_button.set_tooltip_text(_("Close"))
        self.__close_button.set_can_focus(False)
        self.__close_button.set_halign(Gtk.Align.END)
        self.__close_button.set_valign(Gtk.Align.START)
        self.__close_button.set_margin_top(12)
        self.__close_button.set_margin_end(12)
        self.__close_button.connect("clicked", lambda b: self.destroy())
        self.__close_button.show()
        overlay = Gtk.Overlay.new()
        overlay.get_style_context().add_class("lyrics-am")
        overlay.add(self.__view)
        overlay.add_overlay(self.__close_button)
        overlay.show()
        self.add(overlay)
        self.connect("key-press-event", self.__on_key_press_event)
        self.connect("motion-notify-event", self.__on_motion_notify_event)
        self.connect("destroy", self.__on_destroy)

    def do_show(self):
        """
            Setup window for current screen
        """
        Gtk.Window.do_show(self)
        self.__view.populate(App().player.current_track)
        screen = Gdk.Screen.get_default()
        monitor = screen.get_monitor_at_window(App().main_window.get_window())
        self.fullscreen_on_monitor(screen, monitor)
        # Disable screensaver (idle)
        App().inhibitor.override_inhibit(
                Gtk.ApplicationInhibitFlags.IDLE |
                Gtk.ApplicationInhibitFlags.SUSPEND)
        self.__restart_idle()

    def do_hide(self):
        """
            Clean window
        """
        Gtk.Window.do_hide(self)
        self.__stop_idle()
        App().inhibitor.unoverride_inhibit()

    @property
    def miniplayer(self):
        return App().main_window.miniplayer

    @property
    def folded(self):
        return False

    @property
    def toolbar(self):
        return App().main_window.toolbar

    @property
    def container(self):
        """
            No library in this window: use main window one
            @return Container
        """
        return App().main_window.container

############
# PRIVATE  #
############
    def __stop_idle(self):
        if self.__idle_id is not None:
            GLib.source_remove(self.__idle_id)
            self.__idle_id = None

    def __restart_idle(self):
        self.__stop_idle()
        self.__idle_id = GLib.timeout_add(self.__IDLE_MS, self.__on_idle)

    def __on_idle(self):
        """
            Hide pointer and close button
        """
        self.__idle_id = None
        self.__close_button.set_opacity(0)
        window = self.get_window()
        if window is not None:
            self.__reset_cursors(window)
            window.set_cursor(
                Gdk.Cursor.new_from_name(self.get_display(), "none"))
        return False

    def __reset_cursors(self, window):
        """
            Children with their own cursor would keep showing it
            @param window as Gdk.Window
        """
        for child in window.get_children():
            child.set_cursor(None)
            self.__reset_cursors(child)

    def __on_motion_notify_event(self, widget, event):
        """
            Show pointer and close button
            @param widget as Gtk.Widget
            @param event as Gdk.EventMotion
        """
        # Relayouts send motion events without any pointer move
        pointer = (event.x_root, event.y_root)
        if pointer == self.__pointer:
            return False
        self.__pointer = pointer
        if self.__idle_id is None:
            self.__close_button.set_opacity(1)
            self.get_window().set_cursor(None)
        self.__restart_idle()
        return False

    def __on_key_press_event(self, widget, event):
        """
            Esc: leave fullscreen, Space: play/pause
            @param widget as Gtk.Widget
            @param event as Gdk.EventKey
        """
        if event.keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        if event.keyval == Gdk.KEY_space:
            App().player.play_pause()
            return True
        return False

    def __on_destroy(self, widget):
        self.__stop_idle()
