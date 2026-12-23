"use client";

import { useEffect, useState } from "react";
import { engine, type Network } from "./engine";

let shared: Promise<Network> | null = null;

/** The day's routes and stops, fetched once per visit. */
export function useNetwork(): { net: Network | null; error: string | null } {
  const [net, setNet] = useState<Network | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let off = false;
    shared ??= engine<Network>("/network");
    shared.then(
      (n) => !off && setNet(n),
      (e: Error) => {
        shared = null;
        if (!off) setError(e.message);
      },
    );
    return () => {
      off = true;
    };
  }, []);
  return { net, error };
}
