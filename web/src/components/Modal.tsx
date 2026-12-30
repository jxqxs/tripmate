import { useEffect, useRef, type ReactNode } from "react";
import { Icon } from "./icons";

export function Modal({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  const box = useRef<HTMLDialogElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const node = box.current;
    if (!node) return;
    if (!node.open) node.showModal();
    const onCancel = (event: Event) => {
      event.preventDefault();
      closeRef.current();
    };
    node.addEventListener("cancel", onCancel);
    return () => {
      node.removeEventListener("cancel", onCancel);
      if (node.open) node.close();
    };
  }, []);
  return (
    <dialog ref={box} aria-labelledby="modal-title">
      <div className="cap">
        <h2 id="modal-title">{title}</h2>
        <button type="button" className="ico" aria-label="关闭" onClick={() => closeRef.current()}>
          <Icon name="close" />
        </button>
      </div>
      <div className="inner">{children}</div>
    </dialog>
  );
}
