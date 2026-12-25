// Playground subset of chatcn registry icons. Source: packages/icons (svg/).
// Keep only imported paths and mark each factory call as pure for tree shaking.
import {
  type CSSProperties,
  createElement,
  type ForwardRefExoticComponent,
  forwardRef,
  type RefAttributes,
  type SVGAttributes,
} from "react"

/** Shape elements an icon may contain. */
export type IconElement = "path" | "circle" | "rect" | "ellipse" | "line" | "polyline" | "polygon"

/** An icon's drawing: a flat list of [element, attributes] pairs, lucide compatible. */
export type IconNode = ReadonlyArray<readonly [IconElement, Readonly<Record<string, string>>]>

export interface IconProps extends SVGAttributes<SVGSVGElement> {
  /** Width and height. Number means px. Default 24. */
  size?: number | string
  /** Stroke width in viewBox units (24 grid). Default 1.5. */
  strokeWidth?: number | string
  /** Keep the rendered stroke at `strokeWidth` px at any size. */
  absoluteStrokeWidth?: boolean
  /** Stroke color. Default currentColor. */
  color?: string
  /** Accessible name. Renders <title> and sets role="img"; without it the icon is aria-hidden. */
  title?: string
  /**
   * Draw the icon stroke by stroke (needs `chatcn-icons/draw.css` imported once, or the chatcn
   * theme, which carries the same rules). `"hover"`: when the icon is hovered or focused.
   * `"parent"` (or `true`): when the nearest `button`, `a`, `[role=button]` or
   * `[data-icon-trigger]` is. `"mount"`: once, when it appears. Reduced motion keeps the icon
   * still. Without the prop nothing is added.
   */
  draw?: boolean | IconDraw
}

/** When an icon draws itself. */
export type IconDraw = "hover" | "parent" | "mount"

export type Icon = ForwardRefExoticComponent<IconProps & RefAttributes<SVGSVGElement>>

/** Drop-in aliases for code migrating from lucide-react. */
export type LucideIcon = Icon
export type LucideProps = IconProps

const toPascal = (name: string): string =>
  name
    .split("-")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join("")

/**
 * Builds a React icon component from an icon node.
 * `name` is the kebab-case icon name, used for the class `chatcn-icon-<name>` and displayName.
 */
export function createIcon(name: string, iconNode: IconNode): Icon {
  const Component = forwardRef<SVGSVGElement, IconProps>(function ChatcnIcon(
    {
      size = 24,
      strokeWidth = 1.5,
      absoluteStrokeWidth = false,
      color = "currentColor",
      title,
      draw,
      className,
      children,
      ...rest
    },
    ref,
  ) {
    const stroke = absoluteStrokeWidth
      ? (Number(strokeWidth) * 24) / Number.parseFloat(String(size))
      : strokeWidth
    const labelled = Boolean(title || rest["aria-label"] || rest["aria-labelledby"])
    const drawMode = draw === true ? "parent" : draw || undefined
    return createElement(
      "svg",
      {
        ref,
        xmlns: "http://www.w3.org/2000/svg",
        width: size,
        height: size,
        viewBox: "0 0 24 24",
        fill: "none",
        stroke: color,
        strokeWidth: stroke,
        strokeLinecap: "round",
        strokeLinejoin: "round",
        "data-slot": "icon",
        className: className
          ? `chatcn-icon chatcn-icon-${name} ${className}`
          : `chatcn-icon chatcn-icon-${name}`,
        ...(labelled ? { role: "img" } : { "aria-hidden": true }),
        ...(drawMode ? { "data-draw": drawMode } : null),
        ...rest,
      },
      title ? createElement("title", null, title) : null,
      ...iconNode.map(([tag, attrs], i) =>
        createElement(
          tag,
          drawMode
            ? // Path order is draw order: each path's index staggers it (draw.css caps it at 3).
              { key: i, ...attrs, pathLength: 1, style: { "--ci-i": i } as CSSProperties }
            : { key: i, ...attrs },
        ),
      ),
      children,
    )
  })
  Component.displayName = `${toPascal(name)}Icon`
  return Component
}

export const ArrowDownIcon: Icon = /* @__PURE__ */ createIcon("arrow-down", [
  ["path", { d: "m5.5 12.5 4.73 4.73a2.5 2.5 0 0 0 3.54 0l4.73-4.73" }],
  ["path", { d: "M12 5v9" }],
])

export const ArrowUpIcon: Icon = /* @__PURE__ */ createIcon("arrow-up", [
  ["path", { d: "m18.5 11.5-4.73-4.73a2.5 2.5 0 0 0-3.54 0L5.5 11.5" }],
  ["path", { d: "M12 19v-9" }],
])

export const CheckIcon: Icon = /* @__PURE__ */ createIcon("check", [
  ["path", { d: "m4.5 12.75 3.23 3.23a2.5 2.5 0 0 0 3.54 0l8.48-8.48" }],
])

export const ChevronDownIcon: Icon = /* @__PURE__ */ createIcon("chevron-down", [
  ["path", { d: "m6 9.25 4.23 4.23a2.5 2.5 0 0 0 3.54 0L18 9.25" }],
])

export const ChevronRightIcon: Icon = /* @__PURE__ */ createIcon("chevron-right", [
  ["path", { d: "m9.25 18 4.23-4.23a2.5 2.5 0 0 0 0-3.54L9.25 6" }],
])

export const CircleAlertIcon: Icon = /* @__PURE__ */ createIcon("circle-alert", [
  ["path", { d: "M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0" }],
  ["path", { d: "M12 7.75v5" }],
  ["path", { d: "M12 16.25h.01" }],
])

export const CircleStopIcon: Icon = /* @__PURE__ */ createIcon("circle-stop", [
  ["path", { d: "M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0" }],
  [
    "path",
    { d: "M10.75 8.75h2.5a2 2 0 0 1 2 2v2.5a2 2 0 0 1-2 2h-2.5a2 2 0 0 1-2-2v-2.5a2 2 0 0 1 2-2" },
  ],
])

export const CopyIcon: Icon = /* @__PURE__ */ createIcon("copy", [
  [
    "path",
    {
      d: "M11.5 9h7a2.5 2.5 0 0 1 2.5 2.5v7a2.5 2.5 0 0 1-2.5 2.5h-7A2.5 2.5 0 0 1 9 18.5v-7A2.5 2.5 0 0 1 11.5 9",
    },
  ],
  ["path", { d: "M6 15h-.5A2.5 2.5 0 0 1 3 12.5v-7A2.5 2.5 0 0 1 5.5 3h7A2.5 2.5 0 0 1 15 5.5V6" }],
])

export const FileTextIcon: Icon = /* @__PURE__ */ createIcon("file-text", [
  [
    "path",
    {
      d: "M7 2.5h5.88a1.5 1.5 0 0 1 1.06.44l5.12 5.12a1.5 1.5 0 0 1 .44 1.06V19a2.5 2.5 0 0 1-2.5 2.5H7A2.5 2.5 0 0 1 4.5 19V5A2.5 2.5 0 0 1 7 2.5",
    },
  ],
  ["path", { d: "M13.5 3.25v3.5a1.75 1.75 0 0 0 1.75 1.75h3.5" }],
  ["path", { d: "M8.25 12.5h7.5" }],
  ["path", { d: "M8.25 16.5h7.5" }],
  ["path", { d: "M8.25 8.5H10" }],
])

export const GlobeIcon: Icon = /* @__PURE__ */ createIcon("globe", [
  ["path", { d: "M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0" }],
  [
    "path",
    {
      d: "M12.72 3.8a11.9 11.9 0 0 1 0 16.4 1 1 0 0 1-1.44 0 11.9 11.9 0 0 1 0-16.4 1 1 0 0 1 1.44 0",
    },
  ],
  ["path", { d: "M3 12h2.25" }],
  ["path", { d: "M10.75 12h2.5" }],
  ["path", { d: "M18.75 12H21" }],
])

export const PencilIcon: Icon = /* @__PURE__ */ createIcon("pencil", [
  [
    "path",
    {
      d: "m3.79 18.63.87-2.6a1.5 1.5 0 0 1 .36-.58l9.65-9.65a2.5 2.5 0 0 1 3.53 0 2.5 2.5 0 0 1 0 3.53l-9.65 9.65a1.5 1.5 0 0 1-.58.36l-2.6.87a1.25 1.25 0 0 1-1.58-1.58",
    },
  ],
  ["path", { d: "m13.25 7.21 3.54 3.54" }],
])

export const PlugIcon: Icon = /* @__PURE__ */ createIcon("plug", [
  [
    "path",
    { d: "M7.5 8.5h9A1.5 1.5 0 0 1 18 10v1a6 6 0 0 1-6 6 6 6 0 0 1-6-6v-1a1.5 1.5 0 0 1 1.5-1.5" },
  ],
  ["path", { d: "M9.5 2.75V5.5" }],
  ["path", { d: "M14.5 2.75V5.5" }],
  ["path", { d: "M12 17v4.25" }],
])

export const RefreshCwIcon: Icon = /* @__PURE__ */ createIcon("refresh-cw", [
  ["path", { d: "M4.37 13.34A7.76 7.76 0 0 1 14.9 4.81" }],
  ["path", { d: "m13.89 7.95 2.56-1.08a1.88 1.88 0 0 0 .99-2.47l-1.09-2.55" }],
  ["path", { d: "M19.63 10.66A7.76 7.76 0 0 1 9.1 19.19" }],
  ["path", { d: "m10.11 16.05-2.56 1.08a1.88 1.88 0 0 0-.99 2.47l1.09 2.55" }],
])

export const RotateCcwIcon: Icon = /* @__PURE__ */ createIcon("rotate-ccw", [
  ["path", { d: "M5.49 17.46A8.5 8.5 0 1 0 6.54 5.49" }],
  ["path", { d: "m8.21 8.65-2.94-.26a2 2 0 0 1-1.82-2.16l.26-2.94" }],
])

export const SquareTerminalIcon: Icon = /* @__PURE__ */ createIcon("square-terminal", [
  ["path", { d: "M6 3h12a3 3 0 0 1 3 3v12a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3" }],
  ["path", { d: "m7.5 8.75 1.87 1.87a1.25 1.25 0 0 1 0 1.76L7.5 14.25" }],
  ["path", { d: "M12.5 15.25h4" }],
])

export const ToolIcon: Icon = /* @__PURE__ */ createIcon("tool", [
  [
    "path",
    {
      d: "M19.76 6.79a5.25 5.25 0 0 1-7.16 6.88l-6.22 6.21a1.6 1.6 0 0 1-2.26-2.26l6.21-6.22a5.25 5.25 0 0 1 6.88-7.16l-2.42 2.43 2.54 2.54Z",
    },
  ],
])

export const WebSearchIcon: Icon = /* @__PURE__ */ createIcon("web-search", [
  ["path", { d: "M4 10.75a6.75 6.75 0 1 0 13.5 0 6.75 6.75 0 1 0-13.5 0" }],
  ["path", { d: "m15.75 15.75 4.5 4.5" }],
  ["path", { d: "M10.75 6.25C12 7.5 12.5 9 12.5 10.75s-.5 3.25-1.75 4.5" }],
  ["path", { d: "M10.75 6.25C9.5 7.5 9 9 9 10.75s.5 3.25 1.75 4.5" }],
  ["path", { d: "M6.5 10.75H15" }],
])
