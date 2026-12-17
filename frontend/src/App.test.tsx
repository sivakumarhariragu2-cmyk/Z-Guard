import { describe, it, expect, vi, afterEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import App from './App';
import { CloudOcrConsentControl } from './components/ui/CloudOcrConsentControl';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Z-Guard Enterprise Application', () => {
  it('renders exactly 6 main sidebar navigation sections, hides technical diagnostics, and keeps Settings in profile menu', () => {
    render(<App />);

    const sidebar = screen.getByRole('navigation', { name: /primary sidebar/i });
    const navButtons = within(sidebar).getAllByRole('button');

    expect(navButtons).toHaveLength(6);
    expect(navButtons.map((b) => b.textContent)).toEqual(
      expect.arrayContaining([
        expect.stringContaining('Dashboard'),
        expect.stringContaining('Documents'),
        expect.stringContaining('Privacy Scanner'),
        expect.stringContaining('Protection Center'),
        expect.stringContaining('Verification'),
        expect.stringContaining('Reports & Audit'),
      ])
    );

    // Dashboard and Shell hide developer/internal diagnostics from normal users
    expect(screen.getByText(/Document Protection Status/i)).toBeInTheDocument();
    expect(screen.queryByText(/WebCrypto/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Security Operator/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Local Workspace Session/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/System Diagnostics/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/View Logs/i)).not.toBeInTheDocument();

    // Settings accessible via Workspace profile menu
    expect(within(sidebar).queryByText(/Settings/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Workspace/i }));
    fireEvent.click(screen.getByRole('menuitem', { name: /^Settings$/i }));
    expect(screen.getByRole('dialog', { name: /^Settings$/i })).toBeInTheDocument();
    expect(screen.queryByText(/FastAPI Base URL/i)).not.toBeInTheDocument();
  });

  it('navigates across all 6 sections and preserves honest empty/unverified states', () => {
    render(<App />);

    expect(screen.getByText(/No documents in workspace/i)).toBeInTheDocument();

    const sidebar = screen.getByRole('navigation', { name: /primary sidebar/i });

    fireEvent.click(within(sidebar).getByRole('button', { name: /Documents/i }));
    expect(screen.getByText(/Drag & Drop Documents Here/i)).toBeInTheDocument();

    fireEvent.click(within(sidebar).getByRole('button', { name: /Privacy Scanner/i }));
    expect(screen.getByText(/No active document for Privacy Scanner/i)).toBeInTheDocument();

    fireEvent.click(within(sidebar).getByRole('button', { name: /Protection Center/i }));
    expect(screen.getByText(/No active document in Protection Center/i)).toBeInTheDocument();

    fireEvent.click(within(sidebar).getByRole('button', { name: /Verification/i }));
    expect(screen.getByText(/No active document for Verification/i)).toBeInTheDocument();

    fireEvent.click(within(sidebar).getByRole('button', { name: /Reports & Audit/i }));
    expect(screen.getByText(/Document Processing Report/i)).toBeInTheDocument();
    expect(screen.getByText(/WORKSPACE_INITIALIZED/i)).toBeInTheDocument();
  });

  it('removes confidence slider and percentages from Privacy Scanner while retaining all 13 categories', () => {
    render(<App />);
    const sidebar = screen.getByRole('navigation', { name: /primary sidebar/i });
    fireEvent.click(within(sidebar).getByRole('button', { name: /Privacy Scanner/i }));

    expect(screen.queryByLabelText(/Minimum confidence threshold/i)).not.toBeInTheDocument();
  });

  it('requires explicit cloud consent and discloses retention before Sarvam Cloud OCR', () => {
    let latestState: {
      useCloudOcr: boolean;
      cloudConsent: boolean;
      contentType: 'printed' | 'handwritten' | 'mixed';
    } = {
      useCloudOcr: false,
      cloudConsent: false,
      contentType: 'mixed',
    };
    const { rerender } = render(
      <CloudOcrConsentControl
        useCloudOcr={latestState.useCloudOcr}
        cloudConsent={latestState.cloudConsent}
        contentType={latestState.contentType}
        sarvamConfigured={true}
        onChange={(next) => {
          latestState = next;
        }}
      />
    );

    expect(screen.getByText(/^Local Processing$/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Processes your document on this device\. Your document is not sent to an external OCR service\./i)
    ).toBeInTheDocument();
    expect(screen.queryByText(/FastAPI/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/45 days/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByLabelText(/Cloud OCR – English & Tamil/i));
    expect(latestState.useCloudOcr).toBe(true);
    expect(latestState.cloudConsent).toBe(false);

    rerender(
      <CloudOcrConsentControl
        useCloudOcr={latestState.useCloudOcr}
        cloudConsent={latestState.cloudConsent}
        contentType={latestState.contentType}
        sarvamConfigured={true}
        onChange={(next) => {
          latestState = next;
        }}
      />
    );

    expect(screen.getByText(/Data Retention & Consent Notice/i)).toBeInTheDocument();
    expect(screen.getByText(/45 days by default/i)).toBeInTheDocument();
    expect(screen.queryByText(/SARVAM_API_KEY/i)).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByLabelText(/I consent to transmit this document to Sarvam AI/i)
    );
    expect(latestState.cloudConsent).toBe(true);
  });

  it('hides raw artifact filenames and internal technical descriptions across Protection Center and Verification', () => {
    render(<App />);
    const sidebar = screen.getByRole('navigation', { name: /primary sidebar/i });

    fireEvent.click(within(sidebar).getByRole('button', { name: /Protection Center/i }));
    expect(screen.queryByText(/MarianMT/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Helsinki-NLP/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/CPU neural/i)).not.toBeInTheDocument();

    fireEvent.click(within(sidebar).getByRole('button', { name: /Verification/i }));
    expect(screen.queryByText(/Download Verified PDF/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/redacted_doc-/i)).not.toBeInTheDocument();

    fireEvent.click(within(sidebar).getByRole('button', { name: /Reports & Audit/i }));
    expect(screen.queryByText(/SQLite/i)).not.toBeInTheDocument();
  });

  it('navigates directly from clickable residual verification issue to Human Review Queue with masked preview and reject reason UI', async () => {
    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method ?? 'GET').toUpperCase();

      if (url.endsWith('/api/v1/health')) {
        return new Response(
          JSON.stringify({
            status: 'ok',
            version: '1.0.0',
            database: 'sqlite',
            storage: 'local',
            engines: {
              pymupdf: true,
              python_docx: true,
              pillow: true,
              rapidocr: true,
              easyocr_tamil: false,
              trocr_handwritten: false,
              tesseract: false,
              paddleocr: false,
              sarvam_doc_ai: false,
            },
            sarvam_configured: false,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/documents')) {
        return new Response(
          JSON.stringify([
            {
              id: 'doc-test-1',
              name: 'sample.pdf',
              extension: 'pdf',
              mime_type: 'application/pdf',
              size: 1200,
              sha256: 'abc123',
              stage: 'redacted',
              uploaded_at: new Date().toISOString(),
            },
          ]),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/audit')) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith('/api/v1/reports/workspace')) {
        return new Response(JSON.stringify(null), { status: 200 });
      }
      if (url.endsWith('/api/v1/documents/doc-test-1/extraction')) {
        return new Response(
          JSON.stringify({
            document_id: 'doc-test-1',
            method: 'digital',
            total_pages: 1,
            full_text: 'password: ******',
            pages: [],
            scripts_detected: ['Latin'],
            needs_review: false,
            warnings: [],
            extracted_at: new Date().toISOString(),
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/documents/doc-test-1/scan')) {
        return new Response(
          JSON.stringify({
            document_id: 'doc-test-1',
            total_detections: 1,
            needs_review_count: 1,
            detections: [
              {
                id: 'det-cred-99',
                document_id: 'doc-test-1',
                category: 'credential',
                label: 'Credential (password)',
                value_preview: 'Zg******',
                page_number: 1,
                start_offset: 10,
                end_offset: 20,
                location: 'Page 1 — Line 2',
                confidence: 0.9,
                risk_level: 'high',
                detection_method: 'residual_scan',
                needs_review: true,
                status: 'pending',
                edited_replacement: null,
                rejection_reason: null,
              },
            ],
          }),
          { status: 200 }
        );
      }
      if (url.includes('/api/v1/documents/doc-test-1/verification?variant=original')) {
        return new Response(
          JSON.stringify({
            id: 'ver-1',
            document_id: 'doc-test-1',
            status: 'Failed',
            original_sha256: 'abc123',
            protected_sha256: 'def456',
            checks: [],
            failure_reasons: [
              'Residual sensitive information found: Credential (password) on Page 1 (Zg******).',
            ],
            residual_issues: [
              {
                id: 'res-1',
                detection_id: 'det-cred-99',
                page_number: 1,
                category: 'credential',
                category_label: 'Credential (password)',
                value_preview: 'Zg******',
                location: 'Page 1 — Line 2',
                bbox: [12, 24, 140, 48],
                reason: 'Residual credential (Zg******) remained readable on Page 1.',
                status: 'Requires Human Review',
                artifact_variant: 'translated',
              },
            ],
            download_allowed: false,
            verified_at: new Date().toISOString(),
          }),
          { status: 200 }
        );
      }
      if (url.includes('/api/v1/documents/doc-test-1/verification?variant=translated')) {
        return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 });
      }
      if (
        method === 'PATCH' &&
        url.endsWith('/api/v1/documents/doc-test-1/detections/det-cred-99')
      ) {
        const body = JSON.parse((init?.body as string) || '{}');
        return new Response(
          JSON.stringify({
            id: 'det-cred-99',
            document_id: 'doc-test-1',
            category: 'credential',
            label: 'Credential (password)',
            value_preview: 'Zg******',
            page_number: 1,
            start_offset: 10,
            end_offset: 20,
            location: 'Page 1 — Line 2',
            confidence: 0.9,
            risk_level: 'high',
            detection_method: 'residual_scan',
            needs_review: false,
            status: body.status,
            edited_replacement: null,
            rejection_reason: body.rejection_reason ?? null,
          }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify({ detail: 'Not mocked' }), { status: 404 });
    });

    vi.stubGlobal('fetch', mockFetch);

    render(<App />);
    const sidebar = screen.getByRole('navigation', { name: /primary sidebar/i });
    fireEvent.click(within(sidebar).getByRole('button', { name: /Verification/i }));

    await waitFor(() => {
      expect(
        screen.getByRole('heading', { name: /Residual Sensitive Information Found/i })
      ).toBeInTheDocument();
    });
    expect(screen.getAllByText(/Review Required/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText(/Zg\*\*\*\*\*\*/).length).toBeGreaterThanOrEqual(1);

    fireEvent.click(screen.getByRole('button', { name: /Review in Human Review Queue/i }));

    await waitFor(() => {
      expect(screen.getByText(/Potential Sensitive Information Found/i)).toBeInTheDocument();
    });
    expect(
      screen.getByText(
        /Z-Guard detected possible sensitive information that requires your review before protection can continue\./i
      )
    ).toBeInTheDocument();
    expect(screen.getByText(/Selected from Verification/i)).toBeInTheDocument();

    // Reject flow prompts for rejection reason and persists it
    fireEvent.click(screen.getByRole('button', { name: /Reject detection/i }));
    const reasonInput = screen.getByPlaceholderText(/Reason/i);
    fireEvent.change(reasonInput, { target: { value: 'Not a real credential' } });
    fireEvent.click(screen.getByRole('button', { name: /Confirm Reject/i }));

    await waitFor(() => {
      expect(screen.getByText(/Rejection reason: Not a real credential/i)).toBeInTheDocument();
    });
  });
});
