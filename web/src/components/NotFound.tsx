import type { ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import styles from "./Content.module.css";
import shell from "./Shell.module.css";

/** The one page for what is not there or not for this person: it does not say which. */
export function NotFound({
  title,
  children = "Check the address or open Attention.",
}: {
  /** The name of a page the breadcrumb already names: only a screen reader gets it again. */
  title?: string;
  children?: ReactNode;
}) {
  return (
    <section className={styles.sheet} data-not-found="">
      <h1 className={title ? shell.srOnly : undefined}>
        {title ?? "Page not found"}
      </h1>
      <p>{children}</p>
      <Link to="/attention" state={{ navigationKind: "menu" }}>
        Open Attention
      </Link>
    </section>
  );
}
