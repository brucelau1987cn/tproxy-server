package session

import (
	"io"
	"os"
	"strings"
	"syscall"
)

// Fifteen distinct 3-byte IDs with LF separators and an optional final LF.
const maxAccessBytes = 15 * 4

// Walk from a pinned directory, rejecting symlinks at every component, even
// when a directory or the active file is replaced during the walk. Do not
// clean the path: collapsing a symlink/.. pair would change its meaning.
func openAccessFile(path string) *os.File {
	root := "."
	if strings.HasPrefix(path, "/") {
		root = "/"
	}
	const dirFlags = syscall.O_RDONLY | syscall.O_CLOEXEC | syscall.O_DIRECTORY | syscall.O_NOFOLLOW
	dir, err := syscall.Open(root, dirFlags, 0)
	if err != nil {
		return nil
	}
	for {
		part, rest, more := strings.Cut(path, "/")
		if !more {
			break
		}
		path = rest
		if part == "" || part == "." {
			continue
		}
		next, err := syscall.Openat(dir, part, dirFlags, 0)
		syscall.Close(dir)
		if err != nil {
			return nil
		}
		dir = next
	}
	// A substituted FIFO must not block startup, revocation or shutdown.
	fd, err := syscall.Openat(dir, path, syscall.O_RDONLY|syscall.O_CLOEXEC|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_NOCTTY, 0)
	syscall.Close(dir)
	if err != nil {
		return nil
	}
	return os.NewFile(uintptr(fd), path)
}

// Never retain the previous grants or accept a valid prefix on error.
func readAccessFile(path string) map[string]bool {
	f := openAccessFile(path)
	if f == nil {
		return nil
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0444 == 0 || info.Size() > maxAccessBytes {
		return nil
	}
	data, err := io.ReadAll(io.LimitReader(f, maxAccessBytes+1))
	if err != nil || int64(len(data)) != info.Size() {
		return nil
	}
	ids := make(map[string]bool)
	if len(data) == 0 {
		return ids
	}
	for _, id := range strings.Split(strings.TrimSuffix(string(data), "\n"), "\n") {
		if len(id) != 3 || id[0] != 'k' || ids[id] {
			return nil
		}
		if !(id[1] == '0' && id[2] >= '1' && id[2] <= '9' || id[1] == '1' && id[2] >= '0' && id[2] <= '5') {
			return nil
		}
		ids[id] = true
	}
	return ids
}
