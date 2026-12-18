import { Link } from "@tanstack/react-router";
import styles from "./Content.module.css";
export function NotFound() {
  return (
    <section className={styles.sheet}>
      <h1>Page not found</h1>
      <p>Check the address or return to Overview.</p>
      <Link to="/" state={{ navigationKind: "menu" }}>
        Open Overview
      </Link>
    </section>
  );
}
