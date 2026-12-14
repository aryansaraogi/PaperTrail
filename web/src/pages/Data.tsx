import { EmptyState, PageHeader } from '../components/ui';

export function Data() {
  return (
    <>
      <PageHeader
        title="Data"
        description="Everything extracted so far. Every value links back to its source."
      />
      <EmptyState title="No records yet" />
    </>
  );
}
