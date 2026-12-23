import { fields, object, Status, text } from "./Fields";
import styles from "./Views.module.css";

const word = (value: string) =>
  value ? value[0].toUpperCase() + value.slice(1).replaceAll("_", " ") : "";

/** What the platform can do with a resource: each capability, its state and the reason. */
fields.add("capabilities", ({ value, node }) => (
  <div
    className={styles.frame}
    role="region"
    aria-label={node.label}
    tabIndex={0}
  >
    <table className={styles.table}>
      <caption>{node.label}</caption>
      <thead>
        <tr>
          <th scope="col">Capability</th>
          <th scope="col">State</th>
          <th scope="col">Reason</th>
        </tr>
      </thead>
      <tbody>
        {Object.entries(object(value)).map(([name, item]) => (
          <tr key={name}>
            <td>
              <span className={styles.cell}>{word(name)}</span>
            </td>
            <td>
              <span className={styles.cell}>
                <Status
                  value={word(text(object(item).state))}
                  look={node.looks?.[text(object(item).state)]}
                />
              </span>
            </td>
            <td>
              <span className={styles.cell} title={text(object(item).reason)}>
                {text(object(item).reason)}
              </span>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  </div>
));
