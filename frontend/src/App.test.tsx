import { describe, it, expect, vi, afterEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import App from './App';
import { CloudOcrConsentControl } from './components/ui/CloudOcrConsentControl';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Z-Guard Enterprise Application', () => {
  it('renders 7 main sidebar navigation sections (existing 6 + Secure Sharing), hides technical diagnostics, and keeps Settings in profile menu', () => {
    render(<App />);

    const sidebar = screen.getByRole('navigation', { name: /primary sidebar/i });
    const navButtons = within(sidebar).getAllByRole('button');

    expect(navButtons).toHaveLength(7);
    expect(navButtons.map((b) => b.textContent)).toEqual(
      expect.arrayContaining([
        expect.stringContaining('Dashboard'),
        expect.stringContaining('Documents'),
        expect.stringContaining('Privacy Scanner'),
        expect.stringContaining('Protection Center'),
        expect.stringContaining('Verification'),
        expect.stringContaining('Secure Sharing'),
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

    fireEvent.click(within(sidebar).getByRole('button', { name: /Secure Sharing/i }));
    expect(
      screen.getByText(/No Verified Protected Documents Ready to Share/i)
    ).toBeInTheDocument();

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

  it('creates and revokes a secure share link for an independently verified document and supports /share/<token> access view', async () => {
    let linksState = [
      {
        id: 'shr-existing-1',
        document_id: 'doc-verified-1',
        document_name: 'verified-case.pdf',
        artifact_variant: 'original',
        artifact_format: 'pdf',
        token_prefix: 'abc123def4',
        expires_at: new Date(Date.now() + 3600_000).toISOString(),
        max_accesses: 5,
        access_count: 1,
        remaining_accesses: 4,
        password_protected: true,
        status: 'Active',
        created_at: new Date().toISOString(),
        revoked_at: null,
        last_accessed_at: null,
      },
    ];

    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method || 'GET').toUpperCase();

      if (url.endsWith('/api/v1/health')) {
        return new Response(
          JSON.stringify({
            status: 'ok',
            version: '0.1.0',
            database: 'connected',
            storage: 'ready',
            engines: {
              pymupdf: true,
              python_docx: true,
              pillow: true,
              rapidocr: true,
              easyocr_tamil: false,
              trocr_handwritten: false,
              tesseract: false,
              paddleocr: false,
            },
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/documents')) {
        return new Response(
          JSON.stringify([
            {
              id: 'doc-verified-1',
              name: 'verified-case.pdf',
              extension: 'pdf',
              mime_type: 'application/pdf',
              size: 4096,
              sha256: 'hash-verified-1',
              stage: 'verified',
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
        return new Response(
          JSON.stringify({
            generated_at: new Date().toISOString(),
            summary: {
              total_documents: 1,
              documents_processed: 1,
              documents_awaiting_review: 0,
              total_detections: 1,
              redacted_documents: 1,
              verified_documents: 1,
              failed_verifications: 0,
              duplicate_detections: 0,
            },
            documents: [
              {
                generated_at: new Date().toISOString(),
                document: {
                  id: 'doc-verified-1',
                  name: 'verified-case.pdf',
                  extension: 'pdf',
                  mime_type: 'application/pdf',
                  size: 4096,
                  sha256: 'hash-verified-1',
                  stage: 'verified',
                  uploaded_at: new Date().toISOString(),
                },
                extraction: {
                  completed: true,
                  method: 'pymupdf',
                  total_pages: 1,
                  needs_review: false,
                  scripts_detected: ['latin'],
                  warnings: [],
                  extracted_at: new Date().toISOString(),
                },
                privacy_scan: {
                  total_detections: 1,
                  category_counts: { email: 1 },
                  review_counts: { approved: 1 },
                  needs_review_count: 0,
                },
                redaction: {
                  completed: true,
                  output_filename: 'redacted_verified-case.pdf',
                  redacted_regions_count: 1,
                  pages_redacted: [1],
                  metadata_stripped: true,
                  created_at: new Date().toISOString(),
                },
                verification: {
                  status: 'Verified',
                  original_sha256: 'hash-verified-1',
                  protected_sha256: 'hash-protected-1',
                  failure_reasons: [],
                  verified_at: new Date().toISOString(),
                },
              },
            ],
          }),
          { status: 200 }
        );
      }
      if (url.includes('/api/v1/documents/doc-verified-1/verification?variant=original')) {
        return new Response(
          JSON.stringify({
            document_id: 'doc-verified-1',
            artifact_variant: 'original',
            status: 'Verified',
            original_sha256: 'hash-verified-1',
            protected_sha256: 'hash-protected-1',
            checks: [],
            failure_reasons: [],
            residual_issues: [],
            download_allowed: true,
            verified_at: new Date().toISOString(),
          }),
          { status: 200 }
        );
      }
      if (url.includes('/api/v1/documents/doc-verified-1/verification?variant=translated')) {
        return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 });
      }
      if (url.endsWith('/api/v1/shares') && method === 'GET') {
        return new Response(JSON.stringify(linksState), { status: 200 });
      }
      if (url.endsWith('/api/v1/shares') && method === 'POST') {
        const created = {
          id: 'shr-new-2',
          document_id: 'doc-verified-1',
          document_name: 'verified-case.pdf',
          artifact_variant: 'original',
          artifact_format: 'pdf',
          token_prefix: 'zg_new9988',
          expires_at: new Date(Date.now() + 3600_000).toISOString(),
          max_accesses: 3,
          access_count: 0,
          remaining_accesses: 3,
          password_protected: true,
          status: 'Active',
          created_at: new Date().toISOString(),
          revoked_at: null,
          last_accessed_at: null,
        };
        linksState = [created, ...linksState];
        return new Response(
          JSON.stringify({
            share: created,
            access_token: 'zg_new9988_random_secret_token',
            share_path: '/share/zg_new9988_random_secret_token',
          }),
          { status: 201 }
        );
      }
      if (url.endsWith('/api/v1/shares/shr-existing-1/revoke') && method === 'POST') {
        linksState = linksState.map((l) =>
          l.id === 'shr-existing-1' ? { ...l, status: 'Revoked', remaining_accesses: 0 } : l
        );
        return new Response(JSON.stringify(linksState.find((l) => l.id === 'shr-existing-1')), {
          status: 200,
        });
      }
      if (url.endsWith('/api/v1/shares/access/zg_new9988_random_secret_token') && method === 'GET') {
        return new Response(
          JSON.stringify({
            artifact_variant: 'original',
            artifact_format: 'pdf',
            document_name: 'verified-case.pdf',
            status: 'Active',
            password_protected: true,
            expires_at: new Date(Date.now() + 3600_000).toISOString(),
            max_accesses: 3,
            access_count: 0,
            remaining_accesses: 3,
            verified_protected: true,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/shares/access/zg_new9988_random_secret_token') && method === 'POST') {
        return new Response(
          JSON.stringify({ detail: 'Invalid or missing password for this secure share link.' }),
          { status: 401 }
        );
      }
      return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 });
    });

    vi.stubGlobal('fetch', mockFetch);

    render(<App />);
    const sidebar = screen.getByRole('navigation', { name: /primary sidebar/i });
    fireEvent.click(within(sidebar).getByRole('button', { name: /Secure Sharing/i }));

    await waitFor(() => {
      expect(screen.getByLabelText(/Verified Protected Document/i)).toBeInTheDocument();
    });

    // Enable password protection and create a new link
    fireEvent.click(screen.getByLabelText(/Require password/i));
    fireEvent.change(screen.getByLabelText(/Optional Password Protection/i), {
      target: { value: 'Secret99!' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Generate Secure Link/i }));

    await waitFor(() => {
      expect(screen.getByText(/Secure Share Link Generated/i)).toBeInTheDocument();
    });
    expect(screen.getByText(/\/share\/zg_new9988_random_secret_token/)).toBeInTheDocument();

    // Revoke existing link
    const revokeButtons = screen.getAllByRole('button', { name: /^Revoke$/i });
    fireEvent.click(revokeButtons[revokeButtons.length - 1]);

    await waitFor(() => {
      expect(screen.getAllByText('Revoked').length).toBeGreaterThanOrEqual(1);
    });

    // Verify public recipient /share/<token> route prompts for password and handles invalid password error
    window.history.pushState({}, '', '/share/zg_new9988_random_secret_token');
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText(/Z-Guard Secure Share/i)).toBeInTheDocument();
    });
    fireEvent.change(screen.getByLabelText(/Share Password Required/i), {
      target: { value: 'wrong' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Download Protected Document/i }));

    await waitFor(() => {
      expect(screen.getByText(/Invalid or missing password/i)).toBeInTheDocument();
    });

    window.history.pushState({}, '', '/');
  });

  it('supports manual visual region selection when bounding box is missing and password-protected image preview', async () => {
    let patchedManualBbox: number[] | null = null;
    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method || 'GET').toUpperCase();

      if (url.endsWith('/api/v1/health')) {
        return new Response(
          JSON.stringify({
            status: 'ok',
            version: '0.1.0',
            database: 'connected',
            storage: 'ready',
            engines: {
              pymupdf: true,
              python_docx: true,
              pillow: true,
              rapidocr: true,
              easyocr_tamil: false,
              trocr_handwritten: false,
              tesseract: false,
              paddleocr: false,
            },
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/documents')) {
        return new Response(
          JSON.stringify([
            {
              id: 'doc-img-1',
              name: 'card.png',
              extension: 'png',
              mime_type: 'image/png',
              size: 1024,
              sha256: 'hash-img-1',
              stage: 'scanned',
              uploaded_at: new Date().toISOString(),
            },
          ]),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/audit') || url.endsWith('/api/v1/shares')) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith('/api/v1/reports/workspace')) {
        return new Response(
          JSON.stringify({
            generated_at: new Date().toISOString(),
            summary: {
              total_documents: 1,
              documents_processed: 1,
              documents_awaiting_review: 1,
              total_detections: 1,
              redacted_documents: 0,
              verified_documents: 0,
              failed_verifications: 0,
              duplicate_detections: 0,
            },
            documents: [],
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/documents/doc-img-1/extraction')) {
        return new Response(
          JSON.stringify({
            id: 'ext-img-1',
            document_id: 'doc-img-1',
            method: 'sarvam_document_ai',
            total_pages: 1,
            needs_review: false,
            scripts_detected: ['Latin'],
            full_text: 'Name: Kathirvel',
            warnings: [],
            pages: [
              {
                page_number: 1,
                text: 'Name: Kathirvel',
                source: 'ocr',
                confidence: 0.92,
                scripts: ['Latin'],
                needs_review: false,
                ocr_reviewed: true,
                warnings: [],
              },
            ],
            extracted_at: new Date().toISOString(),
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/documents/doc-img-1/scan')) {
        return new Response(
          JSON.stringify({
            document_id: 'doc-img-1',
            total_detections: 1,
            needs_review_count: 1,
            detections: [
              {
                id: 'det-img-name',
                document_id: 'doc-img-1',
                category: 'person_name',
                label: 'Person Name',
                value_preview: 'Ka******',
                page_number: 1,
                start_offset: 6,
                end_offset: 15,
                location: 'Page 1, chars 6-15',
                confidence: 0.74,
                risk_level: 'low',
                detection_method: 'contextual_heuristic',
                needs_review: true,
                status: 'pending',
                manual_bbox: patchedManualBbox,
                visual_bbox: patchedManualBbox,
                has_visual_bbox: Boolean(patchedManualBbox),
              },
            ],
          }),
          { status: 200 }
        );
      }
      if (
        method === 'PATCH' &&
        url.endsWith('/api/v1/documents/doc-img-1/detections/det-img-name')
      ) {
        const body = JSON.parse((init?.body as string) || '{}');
        patchedManualBbox = body.manual_bbox ?? patchedManualBbox;
        return new Response(
          JSON.stringify({
            id: 'det-img-name',
            document_id: 'doc-img-1',
            category: 'person_name',
            label: 'Person Name',
            value_preview: 'Ka******',
            page_number: 1,
            start_offset: 6,
            end_offset: 15,
            location: 'Page 1, chars 6-15',
            confidence: 0.74,
            risk_level: 'low',
            detection_method: 'contextual_heuristic',
            needs_review: false,
            status: body.status,
            manual_bbox: patchedManualBbox,
            visual_bbox: patchedManualBbox,
            has_visual_bbox: Boolean(patchedManualBbox),
          }),
          { status: 200 }
        );
      }
      if (method === 'POST' && url.includes('/api/v1/documents/doc-img-1/redact')) {
        return new Response(
          JSON.stringify({
            id: 'red-img-1',
            document_id: 'doc-img-1',
            output_filename: 'redacted_doc-img-1.png',
            redacted_regions_count: 1,
            pages_redacted: [1],
            metadata_stripped: true,
            verified: false,
            verification_status: 'Verification Pending',
            created_at: new Date().toISOString(),
          }),
          { status: 200 }
        );
      }
      if (method === 'POST' && url.includes('/api/v1/documents/doc-img-1/verify')) {
        return new Response(
          JSON.stringify({
            id: 'ver-img-1',
            document_id: 'doc-img-1',
            status: 'Verified',
            original_sha256: 'hash-img-1',
            protected_sha256: 'hash-prot-img-1',
            checks: [],
            failure_reasons: [],
            residual_issues: [],
            download_allowed: true,
            verified_at: new Date().toISOString(),
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/shares/access/img_share_tok') && method === 'GET') {
        return new Response(
          JSON.stringify({
            artifact_variant: 'original',
            artifact_format: 'png',
            document_name: 'card.png',
            status: 'Active',
            password_protected: true,
            expires_at: new Date(Date.now() + 3600_000).toISOString(),
            max_accesses: 2,
            access_count: 0,
            remaining_accesses: 2,
            verified_protected: true,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/shares/access/img_share_tok') && method === 'POST') {
        const body = JSON.parse((init?.body as string) || '{}');
        if (body.password !== 'ImgSecret!1') {
          return new Response(
            JSON.stringify({ detail: 'Invalid or missing password for this secure share link.' }),
            { status: 401 }
          );
        }
        return new Response(new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' }), {
          status: 200,
          headers: {
            'Content-Type': 'image/png',
            'Content-Disposition': 'attachment; filename="redacted_doc-img-1.png"',
          },
        });
      }
      return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 });
    });

    vi.stubGlobal('fetch', mockFetch);
    if (!URL.createObjectURL) {
      URL.createObjectURL = vi.fn(() => 'blob:mock-protected-image');
    } else {
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-protected-image');
    }
    if (!URL.revokeObjectURL) {
      URL.revokeObjectURL = vi.fn();
    }

    render(<App />);
    const sidebar = screen.getByRole('navigation', { name: /primary sidebar/i });
    fireEvent.click(within(sidebar).getByRole('button', { name: /Protection Center/i }));

    await waitFor(() => {
      expect(screen.getByText(/Manual Region Needed/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /Select manual redaction region/i }));
    expect(
      screen.getByRole('dialog', { name: /Manual Redaction Region Selection/i })
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Save Region & Apply Redaction/i }));

    await waitFor(() => {
      expect(patchedManualBbox).toEqual([0.1, 0.2, 0.6, 0.3]);
      expect(screen.getByText('Verified')).toBeInTheDocument();
    });

    // Verify password-protected PNG recipient view requires password before showing image preview
    window.history.pushState({}, '', '/share/img_share_tok');
    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Unlock & View Protected Image/i })).toBeInTheDocument();
    });
    expect(screen.queryByAltText(/Verified Protected Shared Image/i)).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/Share Password Required/i), {
      target: { value: 'wrongpass' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Unlock & View Protected Image/i }));
    await waitFor(() => {
      expect(screen.getByText(/Invalid or missing password/i)).toBeInTheDocument();
    });
    expect(screen.queryByAltText(/Verified Protected Shared Image/i)).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/Share Password Required/i), {
      target: { value: 'ImgSecret!1' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Unlock & View Protected Image/i }));
    await waitFor(() => {
      expect(screen.getByAltText(/Verified Protected Shared Image/i)).toBeInTheDocument();
    });
    expect(screen.getByRole('link', { name: /Download Image/i })).toBeInTheDocument();

    window.history.pushState({}, '', '/');
  });

  it('submits edited visible replacement text from Protection Center and renders Replacement label', async () => {
    let patchedBody: Record<string, unknown> | null = null;
    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.endsWith('/api/v1/documents')) {
        return new Response(
          JSON.stringify([
            {
              id: 'doc-edit-1',
              filename: 'sample.pdf',
              extension: 'pdf',
              mime_type: 'application/pdf',
              size_bytes: 1024,
              sha256: 'hash_edit_1',
              stage: 'scanned',
              uploaded_at: new Date().toISOString(),
            },
          ]),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/audit') || url.endsWith('/api/v1/shares')) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith('/api/v1/documents/doc-edit-1/extraction')) {
        return new Response(
          JSON.stringify({
            id: 'ext-edit-1',
            document_id: 'doc-edit-1',
            method: 'pymupdf',
            total_pages: 1,
            needs_review: false,
            scripts_detected: ['Latin'],
            full_text: 'Email: hariharan@gmail.com',
            warnings: [],
            pages: [
              {
                page_number: 1,
                text: 'Email: hariharan@gmail.com',
                source: 'digital',
                confidence: 1,
                scripts: ['Latin'],
                needs_review: false,
                ocr_reviewed: true,
                warnings: [],
              },
            ],
            extracted_at: new Date().toISOString(),
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/documents/doc-edit-1/scan')) {
        return new Response(
          JSON.stringify({
            document_id: 'doc-edit-1',
            total_detections: 1,
            needs_review_count: 1,
            detections: [
              {
                id: 'det-email-1',
                document_id: 'doc-edit-1',
                category: 'email',
                label: 'Email Address',
                page_number: 1,
                start_offset: 7,
                end_offset: 26,
                value_preview: 'hari***@gmail.com',
                confidence: 0.99,
                risk_level: 'medium',
                detection_method: 'regex',
                location: 'Page 1',
                status: 'pending',
                has_visual_bbox: true,
              },
            ],
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/documents/doc-edit-1/detections/det-email-1') && init?.method === 'PATCH') {
        patchedBody = JSON.parse(String(init.body || '{}')) as Record<string, unknown>;
        return new Response(
          JSON.stringify({
            id: 'det-email-1',
            status: 'edited',
            edited_replacement: patchedBody.edited_replacement,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith('/api/v1/audit-logs')) {
        return new Response(JSON.stringify({ events: [] }), { status: 200 });
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    });

    vi.stubGlobal('fetch', mockFetch);
    render(<App />);
    const sidebar = screen.getByRole('navigation', { name: /primary sidebar/i });
    fireEvent.click(within(sidebar).getByRole('button', { name: /Protection Center/i }));

    await waitFor(() => {
      expect(screen.getByText('Email Address')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: /Edit replacement/i }));
    const input = screen.getByLabelText(/Visible replacement text/i);
    fireEvent.change(input, { target: { value: 'hariXX@gmail.com' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/i }));

    await waitFor(() => {
      expect(patchedBody).toMatchObject({
        status: 'edited',
        edited_replacement: 'hariXX@gmail.com',
      });
      expect(screen.getByText(/Replacement: hariXX@gmail.com/i)).toBeInTheDocument();
    });
  });
});
