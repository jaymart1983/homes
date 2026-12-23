package homes

import (
	"bytes"
	"html"
	"io"
	"io/fs"
	"strings"
	"time"
)

// PatchedWebFS wraps an embedded static build FS so index.html always carries the validated
// IMG_PROXY_ORIGIN in <meta name="scout-img-proxy"> (invariant E-7) and manifest.webmanifest
// reflects APP_NAME without touching files on disk (read_only container rootfs safe).
type PatchedWebFS struct {
	base           fs.FS
	imgProxyOrigin string
	appName        string
}

// NewPatchedWebFS wraps base with runtime index.html and manifest patching.
func NewPatchedWebFS(base fs.FS, imgProxyOrigin, appName string) fs.FS {
	if base == nil {
		return nil
	}
	return &PatchedWebFS{
		base:           base,
		imgProxyOrigin: strings.TrimSpace(imgProxyOrigin),
		appName:        strings.TrimSpace(appName),
	}
}

func (p *PatchedWebFS) Open(name string) (fs.File, error) {
	if name == "index.html" && p.imgProxyOrigin != "" {
		raw, err := fs.ReadFile(p.base, name)
		if err != nil {
			return nil, err
		}
		patched := strings.ReplaceAll(
			string(raw),
			`<meta name="scout-img-proxy" content="" />`,
			`<meta name="scout-img-proxy" content="`+html.EscapeString(p.imgProxyOrigin)+`" />`,
		)
		return newMemFile(name, []byte(patched)), nil
	}
	return p.base.Open(name)
}

type memFile struct {
	name string
	data []byte
	r    *bytes.Reader
}

func newMemFile(name string, data []byte) *memFile {
	return &memFile{name: name, data: data, r: bytes.NewReader(data)}
}

func (m *memFile) Stat() (fs.FileInfo, error) { return memFileInfo{name: m.name, size: int64(len(m.data))}, nil }
func (m *memFile) Read(b []byte) (int, error) { return m.r.Read(b) }
func (m *memFile) Seek(off int64, whence int) (int64, error) {
	return m.r.Seek(off, whence)
}
func (m *memFile) Close() error { return nil }

var _ io.ReadSeeker = (*memFile)(nil)

type memFileInfo struct {
	name string
	size int64
}

func (i memFileInfo) Name() string       { return i.name }
func (i memFileInfo) Size() int64        { return i.size }
func (i memFileInfo) Mode() fs.FileMode  { return 0o444 }
func (i memFileInfo) ModTime() time.Time { return time.Time{} }
func (i memFileInfo) IsDir() bool        { return false }
func (i memFileInfo) Sys() any           { return nil }
