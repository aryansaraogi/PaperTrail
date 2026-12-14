import { EmptyState, PageHeader } from '../components/ui';

export function Ask() {
  return (
    <>
      <PageHeader title="Ask" description="Ask about your data in plain English." />
      <EmptyState title="No data to ask about yet" />
    </>
  );
}
