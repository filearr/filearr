package tray

// drawing.go carries a Menu over to the real menu, changing only what differs:
// an open menu flickers with every change.

import (
	"fmt"
	"slices"
	"strconv"
)

// maxIconFailures is how often in a row the icon may fail before show gives up.
const maxIconFailures = 3

// bar is the icon and its menu. New entries go to the end.
type bar interface {
	entry(name string) entry // name is the ID of the item
	separator()
	icon(Icon) error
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
	icon    Icon // -1: not known, set it
	failed  int  // times in a row that the icon could not be set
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

// show draws m. An icon that fails is tried again the next time; the error comes
// when it has failed maxIconFailures times in a row.
func (d *drawing) show(m Menu) error {
	var iconErr error
	if m.Icon != d.icon {
		if iconErr = d.bar.icon(m.Icon); iconErr == nil {
			d.icon, d.failed = m.Icon, 0
		} else {
			d.icon = -1
			d.failed++
		}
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
	if d.failed >= maxIconFailures {
		return fmt.Errorf("the icon failed %d times in a row: %w", d.failed, iconErr)
	}
	return nil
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
