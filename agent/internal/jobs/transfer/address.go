package transfer

import (
	"context"
	"net/netip"
	"slices"
)

// The same rules as SHISO's (platform/base/addresses.py); testdata/addresses.json holds the two to each other.

func prefixes(text ...string) (list []netip.Prefix) {
	for _, p := range text {
		list = append(list, netip.MustParsePrefix(p))
	}
	return list
}

var (
	// hidden translate to, or are, IPv4 or local hosts: refused whole. The first is "this network".
	hidden = prefixes("0.0.0.0/8", "64:ff9b::/96", "64:ff9b:1::/48", "::/96", "::ffff:0:0:0/96", "fec0::/10", "5f00::/16")
	// special are not public, though some may be allowed as private ones.
	special = prefixes("100.64.0.0/10", "192.0.0.0/24", "192.0.2.0/24", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
		"240.0.0.0/4", "100::/64", "2001::/23", "2001:db8::/32", "2002::/16", "3fff::/20")
	// except: parts of 2001::/23 that are public.
	except = prefixes("2001:1::1/128", "2001:1::2/128", "2001:3::/32", "2001:4:112::/48", "2001:20::/28", "2001:30::/28")
	// The only blocks of IPv6 that are not reserved: global, unique local, link local and multicast.
	known6 = prefixes("2000::/3", "fc00::/7", "fe80::/10", "ff00::/8")
	class4 = netip.MustParsePrefix("240.0.0.0/4")
)

func within(a netip.Addr, list []netip.Prefix) bool {
	return slices.ContainsFunc(list, func(p netip.Prefix) bool { return p.Contains(a) })
}

func isPublic(a netip.Addr) bool {
	a = a.Unmap()
	if a.IsPrivate() || a.IsLoopback() || a.IsLinkLocalUnicast() || a.IsUnspecified() || a.IsMulticast() || within(a, hidden) {
		return false
	}
	return !within(a, special) || within(a, except)
}

// isOwnMachine: this server or its network link, or an address that hides another one: refused even where private
// addresses are allowed.
func isOwnMachine(a netip.Addr) bool {
	a = a.Unmap()
	reserved := a.Is4() && class4.Contains(a) || a.Is6() && !within(a, known6)
	return a.Zone() != "" || a.IsLoopback() || a.IsLinkLocalUnicast() || a.IsUnspecified() || a.IsMulticast() || reserved || within(a, hidden)
}

// checked is the one address to connect to, looked up now and never again. All of the name's must be allowed.
func (j Job) checked(ctx context.Context, host string, allowPrivate bool) (netip.Addr, error) {
	found, err := j.Lookup(ctx, host)
	switch {
	case err != nil || len(found) == 0:
		return netip.Addr{}, &failure{word: notFound}
	case slices.ContainsFunc(found, isOwnMachine):
		return netip.Addr{}, &failure{word: addressRefused}
	case !allowPrivate && slices.ContainsFunc(found, func(a netip.Addr) bool { return !isPublic(a) }):
		return netip.Addr{}, &failure{word: privateAddress}
	}
	return found[0].Unmap(), nil
}
