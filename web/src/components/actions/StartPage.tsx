import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { preferencesQuery } from "../../lib/interface-state";

export default function StartPage() {
  const preferences = useQuery(preferencesQuery);
  const navigate = useNavigate();
  useEffect(() => {
    if (preferences.isPending) return;
    const value = preferences.data;
    const to =
      value?.start_page === "project"
        ? `/projects/${value.start_project}`
        : value?.start_page === "projects"
          ? "/projects"
          : "/attention";
    void navigate({ to, replace: true });
  }, [preferences.data, preferences.isPending, navigate]);
  return <p role="status">Opening your start page…</p>;
}
