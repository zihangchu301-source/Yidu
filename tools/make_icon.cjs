// Build-time only. See HANDOFF.md for the isolated renderer setup.
const fs = require("node:fs");
const path = require("node:path");
const { Resvg } = require("@resvg/resvg-js");
const root = path.resolve(__dirname, "..");
const res = "android/app/src/main/res/";
const svg = fs.readFileSync(path.join(__dirname, "yidu.svg"), "utf8");

function write(file, bytes) {
  const dest = path.join(root, file);
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  fs.writeFileSync(dest, bytes);
}
function render(source, size) {
  return new Resvg(source, { fitTo: { mode: "width", value: size } }).render().asPng();
}

// Keep the spine legible in the taskbar and title bar.
const micro = svg.replace('stroke-width="46"', 'stroke-width="66"')
  .replace("#655751", "#4b4140").replace("#ffdab2", "#ffc792");

function windowsIcon(sizes) {
  const dir = Buffer.alloc(6 + sizes.length * 16);
  dir.writeUInt16LE(1, 2);
  dir.writeUInt16LE(sizes.length, 4);
  let offset = dir.length;
  const frames = sizes.map((size, i) => {
    const png = render(size <= 24 ? micro : svg, size);
    const pos = 6 + i * 16;
    dir[pos] = dir[pos + 1] = size === 256 ? 0 : size;
    dir.writeUInt16LE(1, pos + 4);
    dir.writeUInt16LE(32, pos + 6);
    dir.writeUInt32LE(png.length, pos + 8);
    dir.writeUInt32LE(offset, pos + 12);
    offset += png.length;
    return png;
  });
  return Buffer.concat([dir, ...frames]);
}
write("icon.ico", windowsIcon([16,20,24,32,40,48,64,96,128,256]));
write("static/brand.png", render(svg, 128));
for (const [dpi, size] of Object.entries({ mdpi:48, hdpi:72, xhdpi:96, xxhdpi:144, xxxhdpi:192 })) {
  write(res + "mipmap-" + dpi + "/ic_launcher.png", render(svg, size));
}

// Launchers crop a 108 dp canvas. Keep the book inside the circular safe zone.
const defs = svg.slice(0, svg.indexOf('<g id="background">'));
const mark = svg.slice(svg.indexOf('<g id="mark">'), svg.lastIndexOf('</svg>'));
const bg = defs + '<rect width="1024" height="1024" fill="url(#ivory)"/></svg>';
const fg = defs + '<g transform="translate(512 512) scale(.68) translate(-512 -512)">' + mark + '</g></svg>';
const mono = fg.replace('fill="url(#peach)"', 'fill="#000"').replace("#655751", "#000");
for (const [name, source] of Object.entries({ background:bg, foreground:fg, monochrome:mono })) {
  write(res + "drawable-nodpi/yidu_" + name + ".png", render(source, 432));
}
