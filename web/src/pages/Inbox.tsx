import { EmptyState, PageHeader } from '../components/ui';

export function Inbox() {
  return (
    <>
      <PageHeader
        title="Inbox"
        description="Drop in invoices, receipts, purchase orders or contracts."
      />
      <EmptyState title="No documents yet" />
    </>
  );
}
