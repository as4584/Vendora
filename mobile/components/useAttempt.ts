import { useRef } from "react";
import { tempId } from "../services/offline/store";

/** One request id per thing being saved: the same body again is the same request. */
export function useAttempt() {
  const last = useRef({ body: "", id: "" });
  return (body: object) => {
    const key = JSON.stringify(body);
    if (last.current.body !== key) last.current = { body: key, id: tempId("stock") };
    return last.current.id;
  };
}
