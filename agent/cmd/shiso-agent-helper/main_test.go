package main

import (
	"errors"
	"os/user"
	"strconv"
	"testing"
)

func TestAUserOrGroupNumberThatIsNoneStopsTheStart(t *testing.T) {
	for _, u := range []user.User{
		{Uid: "4294967296", Gid: "1"}, {Uid: "1", Gid: "4294967296"}, {Uid: "-1", Gid: "1"}, {Uid: "1", Gid: ""},
	} {
		_, _, err := ids(&u)
		var bad *strconv.NumError
		if !errors.As(err, &bad) {
			t.Errorf("uid %q gid %q: %v", u.Uid, u.Gid, err)
		}
	}
	uid, gid, err := ids(&user.User{Uid: "998", Gid: "997"})
	if err != nil || uid != 998 || gid != 997 {
		t.Errorf("good numbers: %d %d %v", uid, gid, err)
	}
}
