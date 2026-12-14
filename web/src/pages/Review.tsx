import { EmptyState, PageHeader } from '../components/ui';

export function Review() {
  return (
    <>
      <PageHeader title="Review" description="Values that need a person to check them." />
      <EmptyState title="Nothing to review" />
    </>
  );
}
