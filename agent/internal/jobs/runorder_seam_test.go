package jobs

// runStep stands in for a variable that the product code has to declare: it is called before and after each record
// that a run of a deploy writes (run.json "accepted", the order's number, run.json "done"), so that a test can see
// what a power cut there leaves. DELETE THIS FILE when the product declares it.
var runStep = func() {}
