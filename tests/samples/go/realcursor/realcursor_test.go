package realcursor

import "testing"

func TestViewPlacesTheRealCursorAtTheCaret(t *testing.T) {
	m := newModel()
	m.input.SetValue("héllo")
	c := m.View().Cursor
	if c == nil {
		t.Fatal("View set no cursor")
	}
	if c.X != 7 || c.Y != 1 { // "> " prompt + 5 runes, one title line above
		t.Fatalf("cursor at (%d,%d), want (7,1)", c.X, c.Y)
	}
}

// From Bubbles v2.2.2 textinput measures display width, so the real cursor
// lands after wide runes as returned, which is what the reference says.
// Through v2.2.1 it counted runes and sat at 2+3.
func TestTextinputCursorCountsCellsForWideRunes(t *testing.T) {
	m := newModel()
	m.input.SetValue("日本語")
	if c := m.View().Cursor; c.X != 2+6 { // "> " prompt + three 2-cell runes
		t.Fatalf("cursor X = %d, want 8; if this is 5, textinput counts runes again and the reference needs its warning back", c.X)
	}
}

func TestBlurredInputHidesTheCursor(t *testing.T) {
	m := newModel()
	m.input.Blur()
	if m.View().Cursor != nil {
		t.Fatal("a blurred input must leave v.Cursor nil so the cursor is hidden")
	}
}

func TestVirtualCursorLeavesTheRealOneUnset(t *testing.T) {
	m := newModel()
	m.input.SetVirtualCursor(true)
	if m.input.Cursor() != nil {
		t.Fatal("with the virtual cursor on, Cursor() must be nil")
	}
}
