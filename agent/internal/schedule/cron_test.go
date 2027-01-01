package schedule

import (
	"testing"
	"time"
	_ "time/tzdata" // the daylight-saving tests must not depend on the machine
)

func at(s string) time.Time {
	t, err := time.Parse("2006-01-02 15:04", s)
	if err != nil {
		panic(err)
	}
	return t
}

func TestParseErrors(t *testing.T) {
	for _, expr := range []string{
		"", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *",
		"* * 0 * *", "* * 32 * *", "* * * 13 *", "* * * * 8",
		"a * * * *", "*/0 * * * *", "5-1 * * * *", "1--2 * * * *",
	} {
		if _, err := Parse(expr); err == nil {
			t.Errorf("Parse(%q): want error, got nil", expr)
		}
	}
}

func TestMatches(t *testing.T) {
	cases := []struct {
		expr string
		when string
		want bool
	}{
		{"* * * * *", "2026-08-03 12:34", true},
		{"0 3 * * *", "2026-08-03 03:00", true},
		{"0 3 * * *", "2026-08-03 03:01", false},
		{"0 3 * * *", "2026-08-03 04:00", false},
		{"*/15 * * * *", "2026-08-03 12:45", true},
		{"*/15 * * * *", "2026-08-03 12:50", false},
		{"30 2-4 * * *", "2026-08-03 04:30", true},
		{"30 2-4 * * *", "2026-08-03 05:30", false},
		{"0 0 1,15 * *", "2026-08-15 00:00", true},
		{"0 0 1,15 * *", "2026-08-14 00:00", false},
		{"0 12 * * 0", "2026-08-02 12:00", true},  // Sunday
		{"0 12 * * 7", "2026-08-02 12:00", true},  // 7 ≡ Sunday
		{"0 12 * * 1", "2026-08-02 12:00", false}, // Monday field, Sunday time
		{"0 4 * 12 *", "2026-12-25 04:00", true},
		{"0 4 * 12 *", "2026-11-25 04:00", false},
		{"10-20/5 * * * *", "2026-08-03 12:15", true},
		{"10-20/5 * * * *", "2026-08-03 12:16", false},
	}
	for _, c := range cases {
		cr, err := Parse(c.expr)
		if err != nil {
			t.Fatalf("Parse(%q): %v", c.expr, err)
		}
		if got := cr.Matches(at(c.when)); got != c.want {
			t.Errorf("%q at %s = %v, want %v", c.expr, c.when, got, c.want)
		}
	}
}

func TestVixieEitherOr(t *testing.T) {
	// Both dom and dow restricted: fires on the 1st AND on every Monday.
	cr, err := Parse("0 0 1 * 1")
	if err != nil {
		t.Fatal(err)
	}
	if !cr.Matches(at("2026-08-01 00:00")) { // Saturday the 1st: dom hit
		t.Error("want dom match on the 1st")
	}
	if !cr.Matches(at("2026-08-03 00:00")) { // Monday the 3rd: dow hit
		t.Error("want dow match on Monday")
	}
	if cr.Matches(at("2026-08-04 00:00")) { // Tuesday the 4th: neither
		t.Error("want no match on a plain Tuesday")
	}
}

func mustParse(t *testing.T, expr string) *Cron {
	t.Helper()
	c, err := Parse(expr)
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func TestCronNext(t *testing.T) {
	cases := []struct {
		expr, after, want string // want "": no match
	}{
		{"0 22 * * *", "2026-08-03 21:59", "2026-08-03 22:00"},
		{"0 22 * * *", "2026-08-03 22:00", "2026-08-04 22:00"},
		{"* * * * *", "2026-12-31 23:59", "2027-01-01 00:00"},
		{"*/15 9-17 * * 1-5", "2026-08-07 17:45", "2026-08-10 09:00"}, // Friday evening to Monday
		{"0 0 1 * 1", "2026-08-01 00:00", "2026-08-03 00:00"},         // either day field
		{"59 23 31 12 *", "2026-12-31 23:59", "2027-12-31 23:59"},
		{"0 0 29 2 *", "2026-08-03 12:00", "2028-02-29 00:00"},
		{"0 0 31 2 *", "2026-08-03 12:00", ""},
	}
	for _, c := range cases {
		cr := mustParse(t, c.expr)
		got, ok := cr.Next(at(c.after))
		if ok != (c.want != "") {
			t.Errorf("%q after %s: ok = %v (%s)", c.expr, c.after, ok, got)
			continue
		}
		if !ok {
			continue
		}
		if !got.Equal(at(c.want)) {
			t.Errorf("%q after %s = %s, want %s", c.expr, c.after, got, c.want)
		}
		if !cr.Matches(got) {
			t.Errorf("%q: %s does not match the expression", c.expr, got)
		}
	}
}

func TestCronNextIgnoresSeconds(t *testing.T) {
	after := at("2026-08-03 21:59").Add(59*time.Second + 999*time.Millisecond)
	got, ok := mustParse(t, "* * * * *").Next(after)
	if want := at("2026-08-03 22:00"); !ok || !got.Equal(want) {
		t.Fatalf("got %s, want %s", got, want)
	}
}

// Around clock changes Next must give what a minute-by-minute look at the clock
// gives: the first later minute that matches. Sao Paulo and Havana change at
// midnight, Troll by two hours, Lord Howe by half an hour.
func TestCronNextAcrossClockChanges(t *testing.T) {
	changes := []struct {
		zone string
		from time.Time
	}{
		{"America/New_York", time.Date(2026, 3, 7, 12, 0, 0, 0, time.UTC)},
		{"America/New_York", time.Date(2026, 10, 31, 12, 0, 0, 0, time.UTC)},
		{"America/Sao_Paulo", time.Date(2018, 11, 3, 12, 0, 0, 0, time.UTC)},
		{"America/Sao_Paulo", time.Date(2018, 2, 17, 12, 0, 0, 0, time.UTC)},
		{"America/Havana", time.Date(2026, 3, 7, 12, 0, 0, 0, time.UTC)},
		{"America/Havana", time.Date(2026, 10, 31, 12, 0, 0, 0, time.UTC)},
		{"Antarctica/Troll", time.Date(2026, 3, 28, 12, 0, 0, 0, time.UTC)},
		{"Antarctica/Troll", time.Date(2026, 10, 24, 12, 0, 0, 0, time.UTC)},
		{"Australia/Lord_Howe", time.Date(2026, 4, 4, 0, 0, 0, 0, time.UTC)},
		{"Australia/Lord_Howe", time.Date(2026, 10, 3, 0, 0, 0, 0, time.UTC)},
	}
	exprs := []string{"0 0 * * *", "30 0 * * 0", "30 1 * * *", "45 2 * * *", "*/20 23 * * *", "15 */6 1,8 * *", "0 0 * * 1"}
	for _, ch := range changes {
		loc, err := time.LoadLocation(ch.zone)
		if err != nil {
			t.Fatal(err)
		}
		for _, expr := range exprs {
			c := mustParse(t, expr)
			for step := 0; step < 48*4; step++ {
				after := ch.from.In(loc).Add(time.Duration(step) * 15 * time.Minute)
				want := after.Add(time.Minute)
				for !c.Matches(want) {
					want = want.Add(time.Minute)
				}
				if got, ok := c.Next(after); !ok || !got.Equal(want) {
					t.Fatalf("%s %q after %s = %s (%v), want %s", ch.zone, expr, after, got, ok, want)
				}
			}
		}
	}
}
