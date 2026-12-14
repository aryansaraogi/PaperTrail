import { EmptyState, PageHeader } from '../components/ui';

export function Reports() {
  return (
    <>
      <PageHeader title="Reports" description="Excel, Word and PDF reports from your data." />
      <EmptyState title="No reports yet" />
    </>
  );
}
