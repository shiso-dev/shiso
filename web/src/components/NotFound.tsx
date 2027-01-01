import type { ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import styles from "./Content.module.css";
import shell from "./Shell.module.css";

/** The one page for what is not there or not for this person: it does not say which. */
export function NotFound({
  title,
  list,
  children = "This page does not exist, or you have no access to it.",
}: {
  /** The name of a page the breadcrumb already names: only a screen reader gets it again. */
  title?: string;
  /** The list of this kind, given only by a page whose person may open it. */
  list?: { route: string; label: string };
  children?: ReactNode;
}) {
  // "/" opens the start page the person chose (StartPage).
  const back = list ?? { route: "/", label: "start page" };
  return (
    <section className={styles.sheet} data-not-found="">
      <h1 className={title ? shell.srOnly : undefined}>
        {title ?? "Page not found"}
      </h1>
      {/* Only a New page names itself: what is said first is that it cannot be done. */}
      {title && <h2 className={styles.cardTitle}>Cannot be created here</h2>}
      <p>{children}</p>
      <Link to={back.route} state={{ navigationKind: "menu" }}>
        Open {back.label}
      </Link>
    </section>
  );
}
