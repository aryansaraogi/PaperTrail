import { useEffect, useRef, useState } from 'react';
import { Document, Page, pdfjs } from 'react-pdf';
import 'react-pdf/dist/Page/TextLayer.css';
import type { BBox, SourceLocation } from '../lib/api';
import { Button, Skeleton } from './ui';

pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  'pdfjs-dist/build/pdf.worker.min.mjs',
  import.meta.url,
).toString();

/** Marks a box on a page. Percentages keep it in place at any zoom. */
function Highlight({ bbox, width, height }: { bbox: BBox; width: number; height: number }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    ref.current?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, [bbox]);
  const pad = 2;
  return (
    <div
      ref={ref}
      data-testid="highlight"
      className="pointer-events-none absolute rounded-sm border-2 border-amber-500 bg-amber-300/35"
      style={{
        left: `${((bbox.x0 - pad) / width) * 100}%`,
        top: `${((bbox.y0 - pad) / height) * 100}%`,
        width: `${((bbox.x1 - bbox.x0 + 2 * pad) / width) * 100}%`,
        height: `${((bbox.y1 - bbox.y0 + 2 * pad) / height) * 100}%`,
      }}
    />
  );
}

export interface ViewerTarget extends Partial<SourceLocation> {
  document_id: number;
  mime_type: string;
}

/** Shows the original file, opened at the target's page with its box highlighted. */
export function SourceViewer({ target }: { target: ViewerTarget }) {
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(0);
  const [pageCount, setPageCount] = useState(1);
  const [page, setPage] = useState(target.page_number ?? 1);

  useEffect(() => setPage(target.page_number ?? 1), [target]);
  useEffect(() => {
    if (!container) return;
    const observer = new ResizeObserver(([entry]) =>
      setWidth(Math.floor(entry!.contentRect.width)),
    );
    observer.observe(container);
    return () => observer.disconnect();
  }, [container]);

  const url = `/api/documents/${target.document_id}/file`;
  const { bbox, page_width: pageWidth, page_height: pageHeight } = target;
  const highlight = bbox && pageWidth && pageHeight && page === target.page_number && (
    <Highlight bbox={bbox} width={pageWidth} height={pageHeight} />
  );

  return (
    <div className="flex h-full min-h-0 flex-col">
      {pageCount > 1 && (
        <div className="flex items-center justify-center gap-3 border-b border-line py-1.5">
          <Button variant="ghost" disabled={page <= 1} onClick={() => setPage(page - 1)}>
            Previous
          </Button>
          <span className="text-muted tabular-nums">
            Page {page} of {pageCount}
          </span>
          <Button variant="ghost" disabled={page >= pageCount} onClick={() => setPage(page + 1)}>
            Next
          </Button>
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-auto bg-sunken p-4">
        <div ref={setContainer} className="relative mx-auto max-w-4xl">
          {target.mime_type === 'application/pdf' ? (
            <Document
              key={target.document_id}
              file={url}
              onLoadSuccess={(pdf) => setPageCount(pdf.numPages)}
              loading={<Skeleton className="h-96" />}
              error={<p className="py-20 text-center text-muted">This PDF cannot be displayed.</p>}
            >
              {width > 0 && (
                <Page
                  pageNumber={Math.min(page, pageCount)}
                  width={width}
                  renderAnnotationLayer={false}
                  loading={<Skeleton className="h-96" />}
                  className="shadow-md"
                >
                  {highlight}
                </Page>
              )}
            </Document>
          ) : (
            <>
              <img src={url} alt="Scanned document" className="w-full shadow-md" />
              {highlight}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

/** A strip of the page around a box, for lists where a full viewer would be too much. */
export function PageSnippet({
  documentId,
  location,
}: {
  documentId: number;
  location: SourceLocation;
}) {
  const { bbox, page_width: width, page_height: height, page_number: page } = location;
  if (!width || !height || !page) return null;
  const visible = bbox ? Math.max(120, bbox.y1 - bbox.y0 + 60) : 240;
  const center = bbox ? (bbox.y0 + bbox.y1) / 2 : visible / 2;
  const top = Math.max(0, Math.min(center - visible / 2, height - visible));
  return (
    <div
      className="relative overflow-hidden rounded-md border border-line bg-white"
      style={{ aspectRatio: `${width} / ${visible}` }}
    >
      <div
        className="absolute inset-x-0"
        style={{ top: `${(-top / visible) * 100}%`, height: `${(height / visible) * 100}%` }}
      >
        <img
          src={`/api/documents/${documentId}/pages/${page}/image`}
          alt={`Page ${page}, around the value in question`}
          className="h-full w-full"
        />
        {bbox && (
          <div
            className="absolute rounded-sm border-2 border-amber-500 bg-amber-300/35"
            style={{
              left: `${((bbox.x0 - 2) / width) * 100}%`,
              top: `${((bbox.y0 - 2) / height) * 100}%`,
              width: `${((bbox.x1 - bbox.x0 + 4) / width) * 100}%`,
              height: `${((bbox.y1 - bbox.y0 + 4) / height) * 100}%`,
            }}
          />
        )}
      </div>
    </div>
  );
}
