package releases

import "golang.org/x/sys/unix"

// What a server keeps of the code of one environment, whatever anybody asks. The fetch job holds its versions to it,
// and the place job its releases.
const (
	MostBytes = 5 << 30 // of the files of one version
	Most      = 20      // versions or releases of one environment
	KeepFree  = 10      // percent of the disk that stays free, at least, of bytes and of files
	MostLinks = 10_000  // of one version
	MostKept  = 8 << 20 // bytes of the paths and targets of all links of a version
	Block     = 4096    // a file or folder takes at least so much of a disk, also an empty one
)

// Short says whether less than percent of the disk is free, and never less than KeepFree.
func Short(st unix.Statfs_t, percent uint64) bool {
	return st.Bavail < st.Blocks/100*max(percent, KeepFree) || st.Ffree < st.Files/100*KeepFree // Files is 0 where there is no limit
}
