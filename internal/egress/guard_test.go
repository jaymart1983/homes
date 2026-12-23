package egress

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"path/filepath"
	"strings"
	"testing"
)

// TestE2SingleEgressGate enforces invariant E-2 across all Go source files:
// no package outside internal/egress/ may open outbound HTTP/TCP connections.
func TestE2SingleEgressGate(t *testing.T) {
	root := filepath.Join("..", "..")
	fset := token.NewFileSet()

	for _, dir := range []string{"cmd", "internal"} {
		base := filepath.Join(root, dir)
		err := filepath.WalkDir(base, func(path string, d fs.DirEntry, err error) error {
			if err != nil {
				return nil
			}
			if d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
				return nil
			}
			rel, _ := filepath.Rel(root, path)
			relSlash := filepath.ToSlash(rel)
			if strings.HasPrefix(relSlash, "internal/egress/") {
				return nil
			}

			file, parseErr := parser.ParseFile(fset, path, nil, 0)
			if parseErr != nil {
				t.Fatalf("parse %s: %v", relSlash, parseErr)
			}

			// Track imported aliases for net/http and net.
			httpAliases := map[string]bool{}
			netAliases := map[string]bool{}
			for _, imp := range file.Imports {
				val := strings.Trim(imp.Path.Value, `"`)
				alias := ""
				if imp.Name != nil {
					alias = imp.Name.Name
				}
				switch val {
				case "net/http":
					if alias == "" {
						alias = "http"
					}
					httpAliases[alias] = true
				case "net":
					if alias == "" {
						alias = "net"
					}
					netAliases[alias] = true
				}
			}

			ast.Inspect(file, func(n ast.Node) bool {
				sel, ok := n.(*ast.SelectorExpr)
				if !ok {
					return true
				}
				ident, ok := sel.X.(*ast.Ident)
				if !ok {
					return true
				}
				if httpAliases[ident.Name] {
					switch sel.Sel.Name {
					case "Get", "Post", "PostForm", "Head", "DefaultClient", "Client", "Transport", "DefaultTransport":
						t.Errorf("E-2 violation in %s: outbound HTTP primitive %s.%s forbidden outside internal/egress/", relSlash, ident.Name, sel.Sel.Name)
					}
				}
				if netAliases[ident.Name] {
					switch sel.Sel.Name {
					case "Dial", "DialTimeout", "Dialer", "DialTCP", "DialUDP", "DialIP":
						t.Errorf("E-2 violation in %s: outbound socket primitive %s.%s forbidden outside internal/egress/", relSlash, ident.Name, sel.Sel.Name)
					}
				}
				return true
			})
			return nil
		})
		if err != nil {
			t.Fatalf("walk %s: %v", dir, err)
		}
	}
}

func TestPortalDenyList(t *testing.T) {
	blocked := []string{
		"https://www.redfin.com/UT/Sandy",
		"https://ssl.cdn-redfin.com/photo/48/a.jpg",
		"https://photos.zillowstatic.com/fp/a.jpg",
		"https://ap.rdcpix.com/123.jpg",
		"https://www.zillow.com/homedetails/1",
		"https://realtor.com/realestateandhomes-detail/x",
		"https://homes.com/property/1",
		"https://trulia.com/p/ut/1",
	}
	for _, raw := range blocked {
		if _, err := ValidateOutboundURL(raw, nil, false); err == nil {
			t.Errorf("expected portal URL %q to be denied", raw)
		}
	}
	if _, err := ValidateOutboundURL("https://homes-img.example.com/r/m/photo/1.jpg", map[string]struct{}{"homes-img.example.com": {}}, false); err != nil {
		t.Errorf("expected allowlisted non-portal host to pass: %v", err)
	}
}
