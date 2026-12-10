import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Gdk, Gio, GLib, GObject, Pango
from pathlib import Path
import subprocess
import displays
import presets as presets_mod
from design import add_classes

WINDOW_SIZE = (440, 420)

# What a dragged row carries. Rows are only ever dragged within this list, so
# the payload is a marker, not data: the dragged preset is kept on the window.
ROW_DRAG_MARK = "display-presets/row"


class PresetsWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Display Presets")
        self.set_default_size(*WINDOW_SIZE)

        self.presets = presets_mod.load()
        self._state = None
        self._rows = []
        self._load_css()
        self._install_actions()
        self._build_ui()
        self._refresh()
        # A cable, GNOME Settings or this app itself moving the screens all
        # end up here, so the list always marks what is actually on screen.
        self._watch_id = displays.watch(self._refresh)

        # Capture phase: the window sees a key before the focused widget, as
        # GTK3's key-press-event on the toplevel did, so Escape and the digit
        # shortcuts work wherever the focus is.
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key_press)
        self.add_controller(keys)

    def _load_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_path(str(Path(__file__).parent / "style.css"))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def _install_actions(self):
        """The row menu's entries, as window actions that take the preset's
        position in the list — a GTK4 menu is a model, not widgets with
        handlers of their own."""
        for name, handler in (("rename", self._rename),
                              ("update", self._update),
                              ("delete", self._delete)):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("i"))
            action.connect("activate",
                           lambda _a, index, h=handler: h(self.presets[index.get_int32()]))
            self.add_action(action)

    # ---- layout ------------------------------------------------------

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # The frame Lyra has: a flat header bar on the window's own ground, no
        # separator line under it — what Adw.ToolbarView gives by default.
        toolbar = Adw.ToolbarView(content=root)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.set_content(toolbar)

        scroller = add_classes(Gtk.ScrolledWindow(), "ds-transparent")
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        self.listbox = add_classes(Gtk.ListBox(), "ds-transparent")
        self.listbox.set_name("preset-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.listbox.set_activate_on_single_click(True)
        self.listbox.connect("row-activated", self._on_row_activated)
        self._drag_row = None
        self._drop_target = None  # (row, "before" | "after")
        drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        drop.connect("motion", self._on_drag_motion)
        drop.connect("leave", lambda *_: self._set_drop_target(None))
        drop.connect("drop", self._on_drag_drop)
        self.listbox.add_controller(drop)
        self.empty_label = add_classes(Gtk.Label(
            label="No presets yet.\nArrange your displays in Settings,\n"
                  "then save the layout below.",
            justify=Gtk.Justification.CENTER), "ds-text-muted")
        self.empty_label.set_name("empty-label")
        self.listbox.set_placeholder(self.empty_label)
        scroller.set_child(self.listbox)
        root.append(scroller)

        self.status_label = add_classes(Gtk.Label(xalign=0), "ds-caption", "ds-text-destructive")
        self.status_label.set_name("status-label")
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.status_label.set_visible(False)
        root.append(self.status_label)

        footer = add_classes(Gtk.Box(spacing=6), "ds-bar", "ds-divider-top")
        footer.set_name("footer")

        # The left part is the save flow and takes whatever width is left: at
        # rest a single "Save current layout" button, which turns into a name
        # entry + Save once clicked. A stack keeps the bar the same height in
        # both states.
        self.save_stack = Gtk.Stack()
        self.save_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.save_stack.set_transition_duration(120)
        self.save_stack.set_hhomogeneous(True)
        self.save_stack.set_vhomogeneous(True)
        self.save_stack.set_hexpand(True)

        btn_start = add_classes(Gtk.Button(label="Save current layout"),
                                "ds-button", "ds-button-accent")
        btn_start.connect("clicked", lambda _: self._open_save_form())
        self.save_stack.add_named(btn_start, "idle")

        form = Gtk.Box(spacing=6)
        self.name_entry = add_classes(Gtk.Entry(), "ds-entry")
        self.name_entry.set_placeholder_text("Preset name")
        self.name_entry.set_hexpand(True)
        self.name_entry.connect("changed", lambda _: self._update_save_button())
        self.name_entry.connect("activate", lambda _: self._save_current())
        form.append(self.name_entry)
        self.btn_save = add_classes(Gtk.Button(label="Save"), "ds-button", "ds-button-accent")
        self.btn_save.connect("clicked", lambda _: self._save_current())
        form.append(self.btn_save)
        self.save_stack.add_named(form, "form")
        footer.append(self.save_stack)

        # Separates the one control that never changes (settings) from the
        # save flow, as in notepanel's bottom bar.
        bar_separator = add_classes(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL),
                                    "ds-separator")
        bar_separator.set_name("bar-separator")
        footer.append(bar_separator)
        btn_settings = add_classes(
            Gtk.Button.new_from_icon_name("emblem-system-symbolic"),
            "ds-button", "ds-button-icon")
        btn_settings.set_tooltip_text("Open display settings")
        btn_settings.connect("clicked", lambda _: self._open_settings())
        footer.append(btn_settings)
        root.append(footer)

    def _build_row(self, index, preset, monitors, current_layout):
        resolved, missing = displays.resolve(preset["layout"], monitors)
        active = not missing and displays.normalized(resolved) == displays.normalized(current_layout)

        row = add_classes(Gtk.ListBoxRow(), "ds-card")
        row.set_name("preset-row")
        row.preset = preset
        row.set_activatable(not missing)
        if active:
            add_classes(row, "selected")

        # The row is its own drag source. The menu button inside claims its
        # press, so it never starts a drag.
        drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
        drag.connect("prepare", self._on_drag_prepare, row)
        drag.connect("drag-begin", self._on_drag_begin, row)
        drag.connect("drag-end", self._on_drag_end, row)
        row.add_controller(drag)
        box = Gtk.Box(spacing=12)
        row.set_child(box)

        # 1-9 apply a preset straight from the keyboard; the number is shown so
        # that is discoverable without a manual.
        key = add_classes(Gtk.Label(label=str(index + 1) if index < 9 else ""),
                          "ds-caption", "ds-text-muted")
        key.set_width_chars(1)
        box.append(key)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_hexpand(True)
        name = add_classes(Gtk.Label(label=preset["name"], xalign=0), "ds-strong")
        name.set_ellipsize(Pango.EllipsizeMode.END)
        text.append(name)
        if missing:
            detail = "Not connected: " + ", ".join(m["connector"] for m in missing)
        else:
            detail = displays.summary(preset["layout"], monitors)
        caption = add_classes(Gtk.Label(label=detail, xalign=0), "ds-caption",
                              "ds-text-destructive" if missing else "ds-text-muted")
        caption.set_ellipsize(Pango.EllipsizeMode.END)
        text.append(caption)
        box.append(text)

        if active:
            box.append(add_classes(Gtk.Image.new_from_icon_name("object-select-symbolic"),
                                   "ds-text-accent"))

        btn_menu = add_classes(Gtk.MenuButton(icon_name="view-more-symbolic"),
                               "ds-button-bare", "ds-text-secondary")
        btn_menu.set_has_frame(False)
        btn_menu.set_name("btn-row-menu")
        btn_menu.set_valign(Gtk.Align.CENTER)
        btn_menu.set_menu_model(self._row_menu(index))
        box.append(btn_menu)
        return row

    def _row_menu(self, index):
        menu = Gio.Menu()
        edit = Gio.Menu()
        edit.append("Rename…", f"win.rename({index})")
        edit.append("Update to current layout", f"win.update({index})")
        menu.append_section(None, edit)
        danger = Gio.Menu()
        danger.append("Delete", f"win.delete({index})")
        menu.append_section(None, danger)
        return menu

    # ---- state -------------------------------------------------------

    def _refresh(self):
        try:
            self._state = displays.current_state()
        except displays.DisplayError as e:
            self._show_error(str(e))
            return
        _serial, monitors, current_layout, _props = self._state
        self.listbox.remove_all()
        self._rows = [self._build_row(i, preset, monitors, current_layout)
                      for i, preset in enumerate(self.presets)]
        for row in self._rows:
            self.listbox.append(row)
        self._update_save_button()

    def _update_save_button(self):
        name = self.name_entry.get_text().strip()
        self.btn_save.set_label("Update" if name and presets_mod.find(self.presets, name) else "Save")
        self.btn_save.set_sensitive(bool(name))

    def _commit(self):
        # A change that went through clears whatever error was showing: the
        # list itself is the confirmation, so success never gets a message.
        self._show_error("")
        try:
            presets_mod.save(self.presets)
        except OSError as e:
            self._show_error(f"Could not save presets: {e.strerror}")
        self._refresh()

    def _show_error(self, text):
        """The status line is for failures only — empty text hides it."""
        self.status_label.set_text(text)
        self.status_label.set_visible(bool(text))

    # ---- actions -----------------------------------------------------

    def _apply(self, preset):
        try:
            displays.apply(preset["layout"])
        except displays.DisplayError as e:
            self._show_error(str(e))
            return
        # Applying is the whole point of opening the window: once it worked,
        # there is nothing left to do here.
        self.close()

    def _on_row_activated(self, _listbox, row):
        # A drag that ends where it began must not read as a click that
        # applies the preset.
        if self._drag_row is not None:
            return
        self._apply(row.preset)

    def _save_current(self):
        name = self.name_entry.get_text().strip()
        if not name or self._state is None:
            return
        layout = self._state[2]
        existing = presets_mod.find(self.presets, name)
        if existing:
            existing["layout"] = layout
        else:
            self.presets.append({"name": name, "layout": layout})
        self._close_save_form()
        self._commit()

    def _open_save_form(self):
        self.name_entry.set_text("")
        self.save_stack.set_visible_child_name("form")
        self.name_entry.grab_focus()

    def _close_save_form(self):
        self.name_entry.set_text("")
        self.save_stack.set_visible_child_name("idle")

    def _update(self, preset):
        if self._state is None:
            return
        preset["layout"] = self._state[2]
        self._commit()

    # ---- reordering --------------------------------------------------

    def _on_drag_prepare(self, source, x, y, row):
        self._drag_row = row
        # The drag icon is the row itself, grabbed where the pointer took it.
        source.set_icon(Gtk.WidgetPaintable.new(row), int(x), int(y))
        return Gdk.ContentProvider.new_for_value(ROW_DRAG_MARK)

    def _on_drag_begin(self, _source, _drag, row):
        add_classes(row, "dragging")

    def _on_drag_end(self, _source, _drag, _delete, row):
        row.remove_css_class("dragging")
        self._set_drop_target(None)
        # Cleared on idle: a release that ends the drag may still arrive as
        # row-activated right after this, and has to find the drag still on.
        GLib.idle_add(self._clear_drag_row)

    def _clear_drag_row(self):
        self._drag_row = None
        return False

    def _drop_position(self, y):
        """Where a drop at `y` lands: (row, "before"|"after"), split at the
        row's middle — or after the last row in the space below them all."""
        row = self.listbox.get_row_at_y(int(y))
        if row is None:
            return (self._rows[-1], "after") if self._rows else None
        ok, bounds = row.compute_bounds(self.listbox)
        if not ok:
            return row, "after"
        middle = bounds.get_y() + bounds.get_height() / 2
        return row, "before" if y < middle else "after"

    def _set_drop_target(self, target):
        if self._drop_target:
            self._drop_target[0].remove_css_class("drop-before")
            self._drop_target[0].remove_css_class("drop-after")
        self._drop_target = target
        if target:
            add_classes(target[0], "drop-" + target[1])

    def _on_drag_motion(self, _target, _x, y):
        if self._drag_row is None:
            return 0
        self._set_drop_target(self._drop_position(y))
        return Gdk.DragAction.MOVE

    def _on_drag_drop(self, _target, _value, _x, y):
        target = self._drop_position(y)
        if self._drag_row is None or not target:
            return False
        return self._move(self._drag_row.preset, target[0].preset, target[1])

    def _move(self, preset, anchor, where):
        """Put `preset` right before or after `anchor`. Answers whether the
        order actually changed."""
        if preset is anchor:
            return False
        order = [p for p in self.presets if p is not preset]
        i = order.index(anchor) + (1 if where == "after" else 0)
        order.insert(i, preset)
        if order == self.presets:
            return False
        self.presets[:] = order
        # After the drop has been answered: rebuilding the list now would
        # destroy the row the drag is still running on.
        GLib.idle_add(lambda: self._commit() and False)
        return True

    def _delete(self, preset):
        self.presets.remove(preset)
        self._commit()

    def _rename(self, preset):
        """A small modal window with the name to edit. GTK4 has no blocking
        dialog run(), so the answer comes back through `finish`."""
        dialog = Adw.Window(title="Rename preset", transient_for=self,
                            modal=True, resizable=False)
        # Any size request lifts Adw.Window's default minimum (360×200), which
        # left blank space under a form this small; its content sizes it.
        dialog.set_size_request(-1, 1)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_name("rename-body")
        # The frame Lyra has: a flat header bar on the window's own ground, no
        # separator line under it — what Adw.ToolbarView gives by default.
        toolbar = Adw.ToolbarView(content=body)
        toolbar.add_top_bar(Adw.HeaderBar())
        dialog.set_content(toolbar)
        entry = add_classes(Gtk.Entry(text=preset["name"]), "ds-entry")
        entry.set_width_chars(28)
        body.append(entry)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        btn_cancel = add_classes(Gtk.Button(label="Cancel"), "ds-button")
        btn_ok = add_classes(Gtk.Button(label="Rename"), "ds-button", "ds-button-accent")
        buttons.append(btn_cancel)
        buttons.append(btn_ok)
        body.append(buttons)
        dialog.set_default_widget(btn_ok)

        def finish(*_):
            name = entry.get_text().strip()
            dialog.destroy()
            if not name or name == preset["name"]:
                return
            clash = presets_mod.find(self.presets, name)
            if clash and clash is not preset:
                self._show_error(f"There is already a preset called “{clash['name']}”")
                return
            preset["name"] = name
            self._commit()

        btn_ok.connect("clicked", finish)
        entry.connect("activate", finish)
        btn_cancel.connect("clicked", lambda _: dialog.destroy())
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, keyval, _code, _state:
                     keyval == Gdk.KEY_Escape and (dialog.destroy() or True))
        dialog.add_controller(keys)
        dialog.present()
        entry.grab_focus()

    def _open_settings(self):
        try:
            subprocess.Popen(["gnome-control-center", "display"])
        except OSError as e:
            self._show_error(f"Could not open Settings: {e.strerror}")

    def _on_key_press(self, _controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            # Escape backs out of the save form first, and only then closes.
            if self.save_stack.get_visible_child_name() == "form":
                self._close_save_form()
            else:
                self.close()
            return True
        # Digits apply a preset — unless the user is typing a name.
        if not self.name_entry.has_focus():
            digit = Gdk.keyval_to_unicode(keyval)
            if ord("1") <= digit <= ord("9"):
                i = digit - ord("1")
                if i < len(self._rows) and self._rows[i].get_activatable():
                    self._apply(self._rows[i].preset)
                return True
        return False
