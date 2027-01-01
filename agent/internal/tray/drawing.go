package tray

// drawing.go carries a Menu over to the real menu, changing only what differs:
// an open menu flickers with every change.

import (
	"slices"
	"strconv"
)

// bar is the icon and its menu. New entries go to the end.
type bar interface {
	entry(name string) entry // name is the ID of the item
	separator()
	icon(Icon)
	tooltip(string)
}

// entry is one line of the menu, as systray.MenuItem has it. Every call but
// Hide also brings a hidden entry back, at its old place.
type entry interface {
	SetTitle(string)
	Enable()
	Disable()
	Hide()
}

// itemOrder gives every item its place; "" is a separator. Pause and resume are
// two entries: a click on one that was just replaced must not do the opposite.
var itemOrder = []string{"", "scan", "pause", "resume", "inventory", "", "settings", "logs", "", "hide"}

type line struct {
	entry
	text              string
	disabled, visible bool
}

type drawing struct {
	bar     bar
	icon    Icon
	tooltip string
	lines   [4]*line
	items   map[string]*line
}

func newDrawing(b bar) *drawing {
	d := &drawing{bar: b, icon: -1, items: map[string]*line{}}
	for i := range d.lines {
		d.lines[i] = &line{entry: b.entry("line" + strconv.Itoa(i)), visible: true}
	}
	for _, id := range itemOrder {
		if id == "" {
			b.separator()
		} else {
			d.items[id] = &line{entry: b.entry(id), visible: true}
		}
	}
	return d
}

func (d *drawing) show(m Menu) {
	if m.Icon != d.icon {
		d.icon = m.Icon
		d.bar.icon(m.Icon)
	}
	if m.Tooltip != d.tooltip {
		d.tooltip = m.Tooltip
		d.bar.tooltip(m.Tooltip)
	}
	for i, text := range m.Lines {
		d.lines[i].set(text, false)
	}
	for id, l := range d.items {
		if !slices.ContainsFunc(m.Items, func(it Item) bool { return it.ID == id }) {
			l.set("", false)
		}
	}
	for _, it := range m.Items {
		if l := d.items[it.ID]; l != nil {
			l.set(it.Text, it.Enabled)
		}
	}
}

// set shows text, or hides the line when it is empty.
func (l *line) set(text string, enabled bool) {
	if text == "" {
		if l.visible {
			l.Hide()
			l.visible = false
		}
		return
	}
	if text != l.text || !l.visible {
		l.SetTitle(text)
		l.text, l.visible = text, true
	}
	if enabled == l.disabled {
		l.disabled = !enabled
		if enabled {
			l.Enable()
		} else {
			l.Disable()
		}
	}
}
