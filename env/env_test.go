package env

import "testing"

func TestLookup(t *testing.T) {
	tests := []struct {
		name     string
		set      map[string]string
		want     string
		wantName string
		wantOk   bool
	}{
		{"none set", nil, "", "", false},
		{"only old name", map[string]string{"SYNQ_X": "old"}, "old", "SYNQ_X", true},
		{"only new name", map[string]string{"QUALITY_X": "new"}, "new", "QUALITY_X", true},
		{"new name wins", map[string]string{"QUALITY_X": "new", "SYNQ_X": "old"}, "new", "QUALITY_X", true},
		{"empty new name falls back", map[string]string{"QUALITY_X": "  ", "SYNQ_X": "old"}, "old", "SYNQ_X", true},
		{"value is trimmed", map[string]string{"QUALITY_X": " new\n"}, "new", "QUALITY_X", true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			t.Setenv("QUALITY_X", "")
			t.Setenv("SYNQ_X", "")
			for k, v := range tt.set {
				t.Setenv(k, v)
			}
			got, gotName, gotOk := Lookup("QUALITY_X", "SYNQ_X")
			if got != tt.want || gotName != tt.wantName || gotOk != tt.wantOk {
				t.Errorf("Lookup() = (%q, %q, %v), want (%q, %q, %v)", got, gotName, gotOk, tt.want, tt.wantName, tt.wantOk)
			}
		})
	}
}

func TestGetFallsBackToLegacyName(t *testing.T) {
	t.Setenv(Token, "")
	t.Setenv("SYNQ_TOKEN", "st-old")
	got, name, ok := Get(Token)
	if got != "st-old" || name != "SYNQ_TOKEN" || !ok {
		t.Errorf("Get(%s) = (%q, %q, %v), want (\"st-old\", \"SYNQ_TOKEN\", true)", Token, got, name, ok)
	}
}

func TestLegacy(t *testing.T) {
	for name, want := range map[string]string{
		Token:             "SYNQ_TOKEN",
		APIEndpoint:       "SYNQ_API_ENDPOINT",
		DbtBin:            "SYNQ_DBT_BIN",
		TargetDir:         "SYNQ_TARGET_DIR",
		CancelGracePeriod: "SYNQ_DBT_CANCEL_GRACE_PERIOD",
	} {
		if got := Legacy(name); got != want {
			t.Errorf("Legacy(%s) = %s, want %s", name, got, want)
		}
	}
}
