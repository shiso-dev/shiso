package taskrun

import (
	"context"
	"runtime"

	"github.com/shirou/gopsutil/v4/cpu"
	"github.com/shirou/gopsutil/v4/disk"
	"github.com/shirou/gopsutil/v4/host"
	"github.com/shirou/gopsutil/v4/mem"
)

const maxDisks = 64

// hostFacts is the observation `host.facts` (generation 0, no lease). Every number is an integer
// and every field is picked by hand: the platform refuses any JSON number with a fraction or an
// exponent (section 5), and gopsutil returns floats for CPU speed and percentages.
func hostFacts(ctx context.Context, rc RunContext) (map[string]any, error) {
	info, err := host.InfoWithContext(ctx)
	if err != nil {
		return nil, err
	}
	facts := map[string]any{
		"agent_version": rc.AgentVersion,
		"os": map[string]any{
			"id":      trim(info.Platform, 64),
			"family":  trim(info.PlatformFamily, 64),
			"version": trim(info.PlatformVersion, 64),
		},
		"kernel":         map[string]any{"version": trim(info.KernelVersion, 128), "arch": trim(info.KernelArch, 32)},
		"hostname":       trim(info.Hostname, 253),
		"uptime_seconds": int64(info.Uptime),
		"boot_time":      int64(info.BootTime),
	}
	cpuFacts := map[string]any{"count": int64(runtime.NumCPU())}
	if n, err := cpu.CountsWithContext(ctx, true); err == nil {
		cpuFacts["count"] = int64(n)
	}
	if cores, err := cpu.InfoWithContext(ctx); err == nil && len(cores) > 0 {
		cpuFacts["model"] = trim(cores[0].ModelName, 128)
	}
	facts["cpu"] = cpuFacts
	if vm, err := mem.VirtualMemoryWithContext(ctx); err == nil {
		facts["memory"] = map[string]any{"total_bytes": int64(vm.Total), "available_bytes": int64(vm.Available)}
	}
	parts, err := disk.PartitionsWithContext(ctx, false)
	if err != nil {
		return nil, err
	}
	disks, unreadable := []any{}, int64(0)
	for _, p := range parts {
		if len(disks) == maxDisks {
			break
		}
		u, err := disk.UsageWithContext(ctx, p.Mountpoint)
		if err != nil {
			unreadable++
			continue
		}
		disks = append(disks, map[string]any{
			"mountpoint": trim(p.Mountpoint, 256), "fstype": trim(p.Fstype, 32),
			"total_bytes": int64(u.Total), "used_bytes": int64(u.Used), "free_bytes": int64(u.Free),
		})
	}
	facts["disks"] = disks
	facts["disks_unreadable"] = unreadable
	return facts, nil
}
