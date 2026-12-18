export interface Point {
  x: number;
  y: number;
}
export interface Box {
  left: number;
  right: number;
  top: number;
  bottom: number;
}
const side = (p: Point, a: Point, b: Point) =>
  (p.x - b.x) * (a.y - b.y) - (a.x - b.x) * (p.y - b.y);

/** Is `p` inside the box, or inside the triangle from `from` (the pointer's last position) to the
 * edge of the open submenu `box` facing it? Moving diagonally toward the submenu stays inside, so
 * the items it crosses on the way must not take the pointer (feature 18). */
export function inSafeTriangle(p: Point, from: Point, box: Box): boolean {
  if (
    p.x >= box.left &&
    p.x <= box.right &&
    p.y >= box.top &&
    p.y <= box.bottom
  )
    return true;
  const edge = from.x <= (box.left + box.right) / 2 ? box.left : box.right;
  const a = { x: edge, y: box.top };
  const b = { x: edge, y: box.bottom };
  const signs = [side(p, from, a), side(p, a, b), side(p, b, from)];
  return signs.every((s) => s >= 0) || signs.every((s) => s <= 0);
}
