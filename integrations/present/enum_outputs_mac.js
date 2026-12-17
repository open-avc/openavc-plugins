ObjC.import("AppKit");
function run() {
    var screens = $.NSScreen.screens;
    var main = screens.objectAtIndex(0).frame;
    var out = [];
    for (var i = 0; i < screens.count; i++) {
        var s = screens.objectAtIndex(i);
        var f = s.frame;
        var id = ObjC.unwrap(s.deviceDescription.objectForKey("NSScreenNumber"));
        out.push({
            id: String(id),
            name: ObjC.unwrap(s.localizedName),
            x: f.origin.x,
            y: main.size.height - (f.origin.y + f.size.height),
            width: f.size.width,
            height: f.size.height,
            primary: i === 0
        });
    }
    return JSON.stringify(out);
}
