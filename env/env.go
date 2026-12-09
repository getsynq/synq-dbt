// Package env reads configuration from environment variables.
//
// Each setting has a new QUALITY_* name and the old SYNQ_* name from before
// the rename to Coalesce Quality. The new name has priority. The old name
// stays supported, so existing setups keep working.
package env

import (
	"os"
	"strings"
)

const (
	Token             = "QUALITY_TOKEN"
	APIEndpoint       = "QUALITY_API_ENDPOINT"
	DbtBin            = "QUALITY_DBT_BIN"
	TargetDir         = "QUALITY_TARGET_DIR"
	CancelGracePeriod = "QUALITY_DBT_CANCEL_GRACE_PERIOD"
	legacyPrefix      = "SYNQ_"
	currentPrefix     = "QUALITY_"
)

// Legacy returns the old SYNQ_* name of a QUALITY_* variable.
func Legacy(name string) string {
	return legacyPrefix + strings.TrimPrefix(name, currentPrefix)
}

// Get returns the value of the QUALITY_* variable name, or of its old SYNQ_*
// name if the new one is not set. It also returns the name it used.
func Get(name string) (value, usedName string, ok bool) {
	return Lookup(name, Legacy(name))
}

// Lookup returns the trimmed value of the first variable in names that is set
// and not blank, and the name of that variable.
func Lookup(names ...string) (value, usedName string, ok bool) {
	for _, n := range names {
		if v := strings.TrimSpace(os.Getenv(n)); v != "" {
			return v, n, true
		}
	}
	return "", "", false
}
