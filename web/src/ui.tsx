import { useEffect, useRef } from "react";
import type { ReactNode } from "react";
import {
  X,
  Wheat,
  Croissant,
  Sandwich,
  Cookie,
  CircleCheck,
} from "lucide-react";
import type { Load } from "./types";
import { time, date } from "./client";

export function Logo() {
  return (
    <strong className="brand">
      <img width="39" height="39" src="/icon.svg" alt="" />
      Demand<span>Sense</span>
    </strong>
  );
}

export function Product({ sku, name }: { sku: string; name: string }) {
  const Sym = sku.includes("croissant")
    ? Croissant
    : sku.includes("bread")
      ? Sandwich
      : sku.includes("bun")
        ? Cookie
        : Wheat;
  return (
    <span className="product">
      <span className={"itemIcon " + tone(sku)}>
        <Sym size={21} />
      </span>
      {name}
    </span>
  );
}
export function tone(sku: string) {
  return sku.includes("croissant")
    ? "honey"
    : sku.includes("bread")
      ? "sage"
      : sku.includes("bun")
        ? "rose"
        : "blue";
}

export function DateLabel({ load, tz }: { load: Load; tz: string }) {
  return (
    <>
      {time(load.start, tz)} –{" "}
      {time(date(load.start) + load.card.bake * 60000, tz)}
    </>
  );
}

export function Dialog({
  title,
  children,
  close,
}: {
  title: string;
  children: ReactNode;
  close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = dialog.current!;
    const opener = document.activeElement;
    el.showModal();
    return () => {
      el.close();
      if (opener instanceof HTMLElement && opener.isConnected)
        opener.focus({ preventScroll: true });
    };
  }, []);
  return (
    <dialog ref={dialog} onCancel={close} aria-label={title}>
      <div className="row">
        <h2>{title}</h2>
        <button className="icon" aria-label="Закрыть окно" onClick={close}>
          <X size={21} />
        </button>
      </div>
      {children}
    </dialog>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="empty">
      <CircleCheck size={26} />
      <div>{children}</div>
    </div>
  );
}

export function Metric({
  name,
  value,
  detail,
  open,
}: {
  open?: () => void;
  name: string;
  value: ReactNode;
  detail?: ReactNode;
}) {
  return (
    <div className="metric">
      <span>
        {open ? (
          <button className="text" onClick={open}>
            {name} ↗
          </button>
        ) : (
          name
        )}
      </span>
      <strong>{value}</strong>
      {detail && <small>{detail}</small>}
    </div>
  );
}
export function Field({
  name,
  label,
  value,
  min = 0,
  step = 1,
  required = true,
}: {
  name: string;
  label: string;
  value?: number;
  min?: number;
  step?: number;
  required?: boolean;
}) {
  return (
    <label>
      {label}
      <input
        type="number"
        name={name}
        min={min}
        step={step}
        defaultValue={value}
        required={required}
      />
    </label>
  );
}
export function Reasons() {
  return (
    <label>
      Причина изменения
      <input
        name="reason"
        placeholder="Например, групповой заказ"
        required
        maxLength={120}
        pattern=".*\S.*"
      />
    </label>
  );
}
export function BreadArt() {
  return (
    <svg className="breadArt" viewBox="0 0 310 198" aria-hidden="true">
      <defs>
        <linearGradient id="crust" x1="0.13" y1="0.08" x2="0.52" y2="0.98">
          <stop stopColor="#ffdc8a" />
          <stop offset=".38" stopColor="#f1a744" />
          <stop offset=".78" stopColor="#cb682c" />
          <stop offset="1" stopColor="#a54620" />
        </linearGradient>
        <linearGradient id="butter" x1="0.1" y1="0.7" x2=".95" y2=".25">
          <stop stopColor="#d07431" />
          <stop offset=".37" stopColor="#ffcd69" />
          <stop offset=".8" stopColor="#f3a043" />
          <stop offset="1" stopColor="#bc5624" />
        </linearGradient>
        <pattern
          id="grain"
          width="13"
          height="12"
          patternUnits="userSpaceOnUse"
        >
          <path
            d="M2 4l1 1m5 3l2 1m0-7h1"
            fill="none"
            stroke="#98421d"
            strokeWidth="1.2"
            strokeLinecap="round"
          />
        </pattern>
      </defs>
      <g transform="rotate(-12 152 101)">
        <ellipse
          cx="153"
          cy="111"
          rx="125"
          ry="62"
          fill="#604319"
          opacity=".09"
        />
        <g
          stroke="#963e1a"
          strokeWidth="2.1"
          strokeLinejoin="round"
          fill="url(#crust)"
        >
          <path d="M45 98C25 109 15 158 24 171c8 2 39-12 53-32Z" />
          <path d="M255 94c21 10 39 61 29 74-11 0-44-13-55-39Z" />
          <path d="M61 71q-32 19-30 55c11 16 32 23 48 22l20-28Z" />
          <path d="M232 63q34 15 43 53-13 25-47 29l-32-37Z" />
          <path
            fill="url(#butter)"
            d="M93 41C60 45 38 84 43 102q19 29 53 24l23-30Z"
          />
          <path
            fill="url(#butter)"
            d="M205 40c28 4 58 34 56 56q-19 31-54 32l-33-37Z"
          />
          <path d="M113 28C82 30 55 65 66 91c6 14 29 35 50 30l32-32Z" />
          <path d="M183 27c34-3 63 22 59 56q-4 23-45 38l-36-28Z" />
          <path d="M100 42c8-25 91-35 106-12 10 17 2 65-10 85-12 11-71 14-83 3C100 99 90 61 100 42Z" />
          <path
            fill="url(#butter)"
            d="M109 31q38-27 90-6c8 14-7 62-22 80-7 7-24 13-38 10-19-24-34-58-30-84Z"
          />
        </g>
        <g fill="none" stroke="#ffdf91" strokeWidth="3" strokeLinecap="round">
          <path d="M114 38q28-22 76-10M116 46q24-17 73-12M123 71q20-15 58-15M126 78q25-14 54-13M138 96q17-9 31-9M71 79q-2-22 21-35M78 83q0-24 16-30M53 94q-3-7 9-23m-23 42 5-10M28 148l5-12M219 45q16 12 13 32M216 53q12 10 9 22M243 72q17 18 2 30M258 102l-7 13M268 126l8 17" />
        </g>
        <g fill="none" stroke="#a14819" strokeWidth="1.5" opacity=".8">
          <path d="M114 51q34-17 77-11M129 85q24-15 50-13m-45 21q17-10 39-10M104 85q8 20 25 31M196 87q-10 25-22 30M87 64q-4 34 19 50M217 68q3 26-18 40M52 93q12 14 29 21M249 90q-4 12-29 22M39 121q12 12 32 15m173-5q17-6 22-18" />
        </g>
        <path
          fill="url(#grain)"
          opacity=".48"
          d="M23 162q6-75 64-117 73-60 143 7 44 31 54 107l-52-27q-78-47-165 6Z"
        />
      </g>
      <g fill="#ca7f30">
        <circle cx="79" cy="160" r="2" />
        <circle cx="87" cy="169" r="1.3" />
        <circle cx="93" cy="157" r="2.3" />
        <circle cx="60" cy="53" r="1.5" />
        <circle cx="256" cy="36" r="2" />
        <circle cx="266" cy="39" r="1.2" />
      </g>
    </svg>
  );
}
