// Package web embeds the compiled SvelteKit 5 static PWA assets into the Homes Go binary.
package web

import (
	"embed"
	"io/fs"
)

//go:embed all:build
var buildFS embed.FS

// StaticFS returns the embedded build/ filesystem root.
func StaticFS() fs.FS {
	sub, err := fs.Sub(buildFS, "build")
	if err != nil {
		return buildFS
	}
	return sub
}
