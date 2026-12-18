package sample

import (
	"context"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/shirou/gopsutil/v4/cpu"
	"github.com/shirou/gopsutil/v4/disk"
	"github.com/shirou/gopsutil/v4/host"
	"github.com/shirou/gopsutil/v4/load"
	"github.com/shirou/gopsutil/v4/mem"
	"github.com/shirou/gopsutil/v4/net"
	"github.com/shirou/gopsutil/v4/process"
)

// HostMetrics is the fixed list of host values, named as in sample.json (after `host.`).
// A test compares it with that file.
var HostMetrics = []string{
	"cpu_permille", "load1_centi", "load5_centi", "load15_centi",
	"mem_total_bytes", "mem_used_bytes", "mem_available_bytes", "swap_used_bytes",
	"disk_total_bytes", "disk_used_bytes", "disk_free_bytes", "inodes_used_permille",
	"disk_read_bps", "disk_write_bps", "net_in_bps", "net_out_bps",
	"uptime_s", "processes", "open_files", "agent_queue", "agent_rss_bytes",
}

const (
	rootPath     = "/"
	fileNrPath   = "/proc/sys/fs/file-nr"
	percentScale = 10  // percent to permille
	loadScale    = 100 // load average to centi-units
)

// hostReader reads the numbers; the byte counters of the previous reading give the per-second rates.
type hostReader struct {
	at                          time.Time
	diskR, diskW, netIn, netOut uint64
}

// read returns the values it could read, keyed `host.<metric>`; one that fails is left out.
func (h *hostReader) read(ctx context.Context, queueLen int) map[string]int64 {
	v := map[string]int64{"host.agent_queue": int64(queueLen)}
	set := func(name string, n float64) { v["host."+name] = int64(max(0, n)) }
	if p, err := cpu.PercentWithContext(ctx, 0, false); err == nil && len(p) == 1 {
		set("cpu_permille", p[0]*percentScale)
	}
	if l, err := load.AvgWithContext(ctx); err == nil {
		set("load1_centi", l.Load1*loadScale)
		set("load5_centi", l.Load5*loadScale)
		set("load15_centi", l.Load15*loadScale)
	}
	if m, err := mem.VirtualMemoryWithContext(ctx); err == nil {
		set("mem_total_bytes", float64(m.Total))
		set("mem_used_bytes", float64(m.Used))
		set("mem_available_bytes", float64(m.Available))
	}
	if s, err := mem.SwapMemoryWithContext(ctx); err == nil {
		set("swap_used_bytes", float64(s.Used))
	}
	if u, err := disk.UsageWithContext(ctx, rootPath); err == nil {
		set("disk_total_bytes", float64(u.Total))
		set("disk_used_bytes", float64(u.Used))
		set("disk_free_bytes", float64(u.Free))
		set("inodes_used_permille", u.InodesUsedPercent*percentScale)
	}
	if up, err := host.UptimeWithContext(ctx); err == nil {
		set("uptime_s", float64(up))
	}
	if pids, err := process.PidsWithContext(ctx); err == nil {
		set("processes", float64(len(pids)))
	}
	if n, ok := openFiles(); ok {
		set("open_files", float64(n))
	}
	if p, err := process.NewProcessWithContext(ctx, int32(os.Getpid())); err == nil {
		if mi, err := p.MemoryInfoWithContext(ctx); err == nil {
			set("agent_rss_bytes", float64(mi.RSS))
		}
	}
	h.rates(ctx, v)
	return v
}

// rates adds the disk and network bytes per second since the last reading (none on the first).
func (h *hostReader) rates(ctx context.Context, v map[string]int64) {
	now := time.Now()
	var dr, dw, ni, no uint64
	disks, derr := disk.IOCountersWithContext(ctx)
	for _, d := range disks {
		dr, dw = dr+d.ReadBytes, dw+d.WriteBytes
	}
	nets, nerr := net.IOCountersWithContext(ctx, false)
	for _, n := range nets {
		ni, no = ni+n.BytesRecv, no+n.BytesSent
	}
	if secs := now.Sub(h.at).Seconds(); !h.at.IsZero() && secs > 0 {
		rate := func(name string, now, before uint64, ok bool) {
			if ok && now >= before {
				v["host."+name] = int64(float64(now-before) / secs)
			}
		}
		rate("disk_read_bps", dr, h.diskR, derr == nil)
		rate("disk_write_bps", dw, h.diskW, derr == nil)
		rate("net_in_bps", ni, h.netIn, nerr == nil)
		rate("net_out_bps", no, h.netOut, nerr == nil)
	}
	h.at, h.diskR, h.diskW, h.netIn, h.netOut = now, dr, dw, ni, no
}

// openFiles is the first number of /proc/sys/fs/file-nr: the file handles in use on the host.
func openFiles() (int64, bool) {
	text, err := os.ReadFile(fileNrPath)
	if err != nil {
		return 0, false
	}
	n, err := strconv.ParseInt(strings.Fields(string(text))[0], 10, 64)
	return n, err == nil
}
