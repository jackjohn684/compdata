// Supabase connection for the public website.
//
// supabaseKey is the project's PUBLISHABLE key (Supabase dashboard: Project Settings → API Keys;
// starts with "sb_publishable_", or the legacy "anon" key). It is meant to be public: the
// database only lets it read (see sql/security.sql). Never put the secret/service_role key or
// the database password here.
window.COMPDATA_CONFIG = {
  supabaseUrl: "https://cwthaazuuywlilesqmsv.supabase.co",
  supabaseKey: "sb_publishable_nGTKIShgNNjRF3AXlajpmQ_VRUq1A9a",
};
