import { test, expect } from "@playwright/test";

const MOCK_USER = {
  authenticated: true,
  user_id: "pat-test-1",
  tenant_id: "1",
  role: "patient",
  full_name: "Test Patient",
  email: "patient@example.com",
  avatar_url: null,
};

// Deterministic clock instants for availability filter verification
const WEDNESDAY_IST_MORNING_UTC = "2026-12-23T04:00:00.000Z"; // Wed 09:30 AM IST
const SATURDAY_IST_MORNING_UTC = "2026-12-26T04:00:00.000Z"; // Sat 09:30 AM IST
const SUNDAY_IST_MORNING_UTC = "2026-12-27T04:00:00.000Z"; // Sun 09:30 AM IST
const TZ_BOUNDARY_FRI_UTC = "2026-12-25T20:00:00.000Z"; // Fri 20:00 UTC | Sat 01:30 IST | Fri 15:00 EST

async function mockFindDoctorsApis(page, doctors, slotsByDoctorId = {}) {
  await page.route("http://localhost:8000/**", async (route) => {
    const url = new URL(route.request().url());
    const { pathname } = url;

    if (pathname === "/auth/me" || pathname === "/patient/profile") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(MOCK_USER),
      });
    }
    if (pathname === "/patient/family-members") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([]),
      });
    }
    if (pathname === "/patient/booking-options") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          appointment_types: ["Initial Consultation"],
          visit_formats: ["Video Consultation"],
        }),
      });
    }
    if (
      pathname === "/public/doctors" ||
      pathname === "/patient/doctors" ||
      pathname === "/api/v1/patient/doctors"
    ) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(doctors),
      });
    }
    if (pathname.endsWith("/availability")) {
      const match = pathname.match(/\/doctors\/([^/]+)\/availability$/);
      const docId = match ? match[1] : "";
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(slotsByDoctorId[docId] || []),
      });
    }
    if (pathname.endsWith("/pricing")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          base_fee_paise: 50000,
          platform_fee_paise: 5000,
          total_payable_paise: 55000,
          currency: "INR",
        }),
      });
    }
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([]),
    });
  });
}

function filterSelect(page, labelText) {
  return page
    .locator("aside label", { hasText: labelText })
    .locator("..")
    .locator("select");
}

test.describe("Find Doctors end-to-end verification", () => {
  test("missing bio/qualifications/experience show truthful states, formatted name/language, accurate count, and disabled booking when no slots exist", async ({
    page,
  }) => {
    await mockFindDoctorsApis(page, [
      {
        id: "11111111-1111-1111-1111-111111111111",
        full_name: "Dr.Ananya hegde",
        specialty: "Cardiology",
        clinic_name: "Kaizen Heart Clinic",
        fee_paise: 50000,
        total_payable_paise: 50000,
        currency: "INR",
        timezone: "Asia/Kolkata",
        supported_languages: ["english"],
        registration_number: "KMC-12345",
        qualifications: [],
        experience_years: null,
        approved_for_consultation: true,
        bio: null,
      },
    ]);

    await page.goto("/find-doctors");

    const listing = page.getByRole("region", {
      name: "Available Doctors Listing",
    });

    // Accurate count without "available"
    await expect(listing.getByText("Showing 1 doctor")).toBeVisible();
    await expect(listing.getByText("available doctor")).toHaveCount(0);

    // Standardized name, initials, and language capitalization
    await expect(
      listing.getByRole("button", { name: "Dr. Ananya Hegde" }),
    ).toBeVisible();
    await expect(listing.getByText("Dr.Ananya hegde")).toHaveCount(0);
    await expect(listing.getByText("AH", { exact: true })).toBeVisible();
    await expect(listing.getByText("English", { exact: true })).toBeVisible();

    // No hardcoded qualifications/experience badges
    await expect(listing.getByText(/MBBS, MD/i)).toHaveCount(0);
    await expect(listing.getByText(/5\+?\s*Yrs Exp/i)).toHaveCount(0);

    // Disabled booking button when no slots exist
    const noSlotsBtn = listing.getByRole("button", { name: /No Slots/i });
    await expect(noSlotsBtn).toBeDisabled();

    // Profile modal checks
    await listing.getByRole("button", { name: "Profile" }).click();
    await expect(
      page.getByRole("heading", { name: "Dr. Ananya Hegde" }),
    ).toBeVisible();
    await expect(
      page.getByText(
        "No clinical description has been provided for this doctor's profile yet.",
      ),
    ).toBeVisible();
    await expect(
      page.getByText(/providing high-quality teleconsultations/i),
    ).toHaveCount(0);
    await expect(page.getByText("Not specified")).toHaveCount(2);
    await expect(page.getByText("KMC-12345")).toBeVisible();
    await expect(
      page.getByRole("button", { name: /Book Consultation Now/i }),
    ).toHaveCount(0);
  });

  test("renders actual doctor profile fields from API and preserves formatting across listing, profile modal, and booking modal", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date(WEDNESDAY_IST_MORNING_UTC) });
    const docId = "22222222-2222-2222-2222-222222222222";
    const profileBio =
      "Senior consultant specializing in preventive cardiology and hypertension.";
    const slotStart = "2026-12-23T06:00:00.000Z";
    const slotEnd = "2026-12-23T06:30:00.000Z";

    await mockFindDoctorsApis(
      page,
      [
        {
          id: docId,
          full_name: "Dr.Ananya hegde",
          specialty: "Cardiology",
          clinic_name: "Kaizen Heart Clinic",
          fee_paise: 55000,
          base_fee_paise: 50000,
          platform_fee_paise: 5000,
          total_payable_paise: 55000,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["english", "kannada"],
          registration_number: "KMC-98765",
          qualifications: ["MBBS", "DM Cardiology"],
          experience_years: 12,
          approved_for_consultation: true,
          bio: profileBio,
        },
      ],
      {
        [docId]: [
          {
            id: "slot-1",
            doctor_id: docId,
            starts_at: slotStart,
            ends_at: slotEnd,
            timezone: "Asia/Kolkata",
          },
        ],
      },
    );

    await page.goto("/find-doctors");

    const listing = page.getByRole("region", {
      name: "Available Doctors Listing",
    });

    // Listing card matches API data
    await expect(
      listing.getByRole("button", { name: "Dr. Ananya Hegde" }),
    ).toBeVisible();
    await expect(listing.getByText("12 Yrs Exp")).toBeVisible();
    await expect(listing.getByText("MBBS, DM Cardiology")).toBeVisible();
    await expect(listing.getByText("English, Kannada")).toBeVisible();
    await expect(listing.getByText("₹ 550.00")).toBeVisible();
    await expect(listing.getByText("1 open")).toBeVisible();

    // Profile modal matches API data
    await listing.getByRole("button", { name: "Profile" }).click();
    await expect(
      page.getByRole("heading", { name: "Dr. Ananya Hegde" }),
    ).toBeVisible();
    await expect(page.getByText(profileBio)).toBeVisible();
    await expect(page.getByText("12 Years")).toBeVisible();
    await expect(page.getByText("KMC-98765")).toBeVisible();
    await expect(page.getByText("English, Kannada").nth(1)).toBeVisible();

    // Booking modal opens from profile modal and uses formatted name
    await page.getByRole("button", { name: /Book Consultation Now/i }).click();
    await expect(
      page.getByRole("heading", { name: "Dr. Ananya Hegde (Cardiology)" }),
    ).toBeVisible();
  });

  test("supports search, specialty, language, availability filters, sorting, and reset on a deterministic weekday", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date(WEDNESDAY_IST_MORNING_UTC) });

    const todayDocId = "33333333-3333-3333-3333-333333333331";
    const weekDocId = "33333333-3333-3333-3333-333333333332";
    const weekendDocId = "33333333-3333-3333-3333-333333333333";
    const noFeeDocId = "33333333-3333-3333-3333-333333333334";

    const todaySlot = "2026-12-23T05:00:00.000Z"; // Wed 10:30 AM IST (today + this week, NOT weekend)
    const todayEnd = "2026-12-23T05:30:00.000Z";
    const weekdaySlot = "2026-12-25T05:00:00.000Z"; // Fri 10:30 AM IST (this week only)
    const weekendSlot = "2027-01-02T06:00:00.000Z"; // Sat 11:30 AM IST, 10 days ahead (weekend only)

    await mockFindDoctorsApis(
      page,
      [
        {
          id: todayDocId,
          full_name: "Dr.Ananya hegde",
          specialty: "Cardiology",
          clinic_name: "Kaizen Heart Clinic",
          fee_paise: 80000,
          total_payable_paise: 80000,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["english", "kannada"],
          registration_number: "KMC-101",
          qualifications: ["MBBS", "MD"],
          experience_years: 10,
          approved_for_consultation: true,
          bio: "Cardiology specialist.",
        },
        {
          id: weekDocId,
          full_name: "dr. rohan verma",
          specialty: "Dermatology",
          clinic_name: "Skin Care Center",
          fee_paise: 40000,
          total_payable_paise: 40000,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["English", "hindi"],
          registration_number: "KMC-102",
          qualifications: ["MBBS", "DDVL"],
          experience_years: 6,
          approved_for_consultation: true,
          bio: "Dermatology specialist.",
        },
        {
          id: weekendDocId,
          full_name: "MEERA NAIR",
          specialty: "Pediatrics",
          clinic_name: "Kids Wellness Hub",
          fee_paise: 60000,
          total_payable_paise: 60000,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["malayalam", "english"],
          registration_number: "KMC-103",
          qualifications: ["MBBS", "DCH"],
          experience_years: 8,
          approved_for_consultation: true,
          bio: "Pediatrics specialist.",
        },
        {
          id: noFeeDocId,
          full_name: "vikram desai",
          specialty: "Orthopedics",
          clinic_name: "Bone & Joint Clinic",
          fee_paise: null,
          total_payable_paise: null,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["hindi"],
          registration_number: "KMC-104",
          qualifications: [],
          experience_years: null,
          approved_for_consultation: true,
          bio: null,
        },
      ],
      {
        [todayDocId]: [
          {
            id: "s-today",
            doctor_id: todayDocId,
            starts_at: todaySlot,
            ends_at: todayEnd,
            timezone: "Asia/Kolkata",
          },
        ],
        [weekDocId]: [
          {
            id: "s-week",
            doctor_id: weekDocId,
            starts_at: weekdaySlot,
            ends_at: new Date(
              new Date(weekdaySlot).getTime() + 30 * 60_000,
            ).toISOString(),
            timezone: "Asia/Kolkata",
          },
        ],
        [weekendDocId]: [
          {
            id: "s-weekend",
            doctor_id: weekendDocId,
            starts_at: weekendSlot,
            ends_at: new Date(
              new Date(weekendSlot).getTime() + 30 * 60_000,
            ).toISOString(),
            timezone: "Asia/Kolkata",
          },
        ],
      },
    );

    await page.goto("/find-doctors");
    const listing = page.getByRole("region", {
      name: "Available Doctors Listing",
    });
    const applyBtn = page.getByRole("button", { name: /Apply Filters/i });
    const searchInput = page.getByPlaceholder("Name, specialty, or clinic…");

    // Initial count & deduplicated capitalized language dropdown options
    await expect(listing.getByText("Showing 4 doctors")).toBeVisible();
    const langOptions = await filterSelect(page, "Language")
      .locator("option")
      .allTextContents();
    expect(langOptions).toEqual([
      "All Languages",
      "English",
      "Hindi",
      "Kannada",
      "Malayalam",
    ]);

    // Search by raw unspaced name
    await searchInput.fill("Dr.Ananya");
    await applyBtn.click();
    await expect(listing.getByText("Showing 1 doctor")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Ananya Hegde" }),
    ).toBeVisible();

    // Reset
    await page.getByRole("button", { name: "Reset All" }).click();
    await expect(listing.getByText("Showing 4 doctors")).toBeVisible();

    // Search by clinic
    await searchInput.fill("Skin Care");
    await applyBtn.click();
    await expect(listing.getByText("Showing 1 doctor")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Rohan Verma" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Reset All" }).click();

    // Specialty filter
    await filterSelect(page, "Specialty").selectOption("Pediatrics");
    await applyBtn.click();
    await expect(
      listing.getByText("Showing 1 doctor in Pediatrics"),
    ).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Meera Nair" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Reset All" }).click();

    // Language filter
    await filterSelect(page, "Language").selectOption("Hindi");
    await applyBtn.click();
    await expect(listing.getByText("Showing 2 doctors")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Rohan Verma" }),
    ).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Vikram Desai" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Reset All" }).click();

    // Availability: Available this week (excludes weekend doc 8-14d away & no-slot doc)
    await filterSelect(page, "Availability").selectOption(
      "Available this week",
    );
    await applyBtn.click();
    await expect(listing.getByText("Showing 2 doctors")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Ananya Hegde" }),
    ).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Rohan Verma" }),
    ).toBeVisible();

    // Availability: Weekend availability
    await filterSelect(page, "Availability").selectOption(
      "Weekend availability",
    );
    await applyBtn.click();
    await expect(listing.getByText("Showing 1 doctor")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Meera Nair" }),
    ).toBeVisible();

    // Availability: Available today
    await filterSelect(page, "Availability").selectOption("Available today");
    await applyBtn.click();
    await expect(listing.getByText("Showing 1 doctor")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Ananya Hegde" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Reset All" }).click();

    // Sorting: Fee Low to High (null fee must sort LAST)
    await filterSelect(page, "Sort By").selectOption("Fee: Low to High");
    await applyBtn.click();
    const lowToHighNames = await listing
      .locator("button.text-base.font-bold")
      .allTextContents();
    expect(lowToHighNames).toEqual([
      "Dr. Rohan Verma",
      "Dr. Meera Nair",
      "Dr. Ananya Hegde",
      "Dr. Vikram Desai",
    ]);

    // Sorting: Fee High to Low (null fee must still sort LAST)
    await filterSelect(page, "Sort By").selectOption("Fee: High to Low");
    await applyBtn.click();
    const highToLowNames = await listing
      .locator("button.text-base.font-bold")
      .allTextContents();
    expect(highToLowNames).toEqual([
      "Dr. Ananya Hegde",
      "Dr. Meera Nair",
      "Dr. Rohan Verma",
      "Dr. Vikram Desai",
    ]);
  });

  test("Saturday clock classifies same-day Saturday slot as Today, This Week, and Weekend", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date(SATURDAY_IST_MORNING_UTC) });
    const satDocId = "44444444-4444-4444-4444-444444444441";
    const monDocId = "44444444-4444-4444-4444-444444444442";

    await mockFindDoctorsApis(
      page,
      [
        {
          id: satDocId,
          full_name: "Dr. Saturday Care",
          specialty: "General Medicine",
          clinic_name: "Weekend Clinic",
          fee_paise: 50000,
          total_payable_paise: 50000,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["English"],
          approved_for_consultation: true,
        },
        {
          id: monDocId,
          full_name: "Dr. Monday Care",
          specialty: "General Medicine",
          clinic_name: "Weekday Clinic",
          fee_paise: 50000,
          total_payable_paise: 50000,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["English"],
          approved_for_consultation: true,
        },
      ],
      {
        [satDocId]: [
          {
            id: "sat-slot",
            doctor_id: satDocId,
            starts_at: "2026-12-26T06:00:00.000Z", // Sat 11:30 AM IST
            ends_at: "2026-12-26T06:30:00.000Z",
            timezone: "Asia/Kolkata",
          },
        ],
        [monDocId]: [
          {
            id: "mon-slot",
            doctor_id: monDocId,
            starts_at: "2026-12-28T05:00:00.000Z", // Mon 10:30 AM IST
            ends_at: "2026-12-28T05:30:00.000Z",
            timezone: "Asia/Kolkata",
          },
        ],
      },
    );

    await page.goto("/find-doctors");
    const listing = page.getByRole("region", {
      name: "Available Doctors Listing",
    });
    const applyBtn = page.getByRole("button", { name: /Apply Filters/i });

    await filterSelect(page, "Availability").selectOption("Available today");
    await applyBtn.click();
    await expect(listing.getByText("Showing 1 doctor")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Saturday Care" }),
    ).toBeVisible();

    await filterSelect(page, "Availability").selectOption(
      "Weekend availability",
    );
    await applyBtn.click();
    await expect(listing.getByText("Showing 1 doctor")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Saturday Care" }),
    ).toBeVisible();

    await filterSelect(page, "Availability").selectOption(
      "Available this week",
    );
    await applyBtn.click();
    await expect(listing.getByText("Showing 2 doctors")).toBeVisible();
  });

  test("Sunday clock classifies same-day Sunday slot as Today, This Week, and Weekend", async ({
    page,
  }) => {
    await page.clock.install({ time: new Date(SUNDAY_IST_MORNING_UTC) });
    const sunDocId = "55555555-5555-5555-5555-555555555551";
    const tueDocId = "55555555-5555-5555-5555-555555555552";

    await mockFindDoctorsApis(
      page,
      [
        {
          id: sunDocId,
          full_name: "Dr. Sunday Care",
          specialty: "General Medicine",
          clinic_name: "Sunday Clinic",
          fee_paise: 50000,
          total_payable_paise: 50000,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["English"],
          approved_for_consultation: true,
        },
        {
          id: tueDocId,
          full_name: "Dr. Tuesday Care",
          specialty: "General Medicine",
          clinic_name: "Weekday Clinic",
          fee_paise: 50000,
          total_payable_paise: 50000,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["English"],
          approved_for_consultation: true,
        },
      ],
      {
        [sunDocId]: [
          {
            id: "sun-slot",
            doctor_id: sunDocId,
            starts_at: "2026-12-27T06:00:00.000Z", // Sun 11:30 AM IST
            ends_at: "2026-12-27T06:30:00.000Z",
            timezone: "Asia/Kolkata",
          },
        ],
        [tueDocId]: [
          {
            id: "tue-slot",
            doctor_id: tueDocId,
            starts_at: "2026-12-29T05:00:00.000Z", // Tue 10:30 AM IST
            ends_at: "2026-12-29T05:30:00.000Z",
            timezone: "Asia/Kolkata",
          },
        ],
      },
    );

    await page.goto("/find-doctors");
    const listing = page.getByRole("region", {
      name: "Available Doctors Listing",
    });
    const applyBtn = page.getByRole("button", { name: /Apply Filters/i });

    await filterSelect(page, "Availability").selectOption("Available today");
    await applyBtn.click();
    await expect(listing.getByText("Showing 1 doctor")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Sunday Care" }),
    ).toBeVisible();

    await filterSelect(page, "Availability").selectOption(
      "Weekend availability",
    );
    await applyBtn.click();
    await expect(listing.getByText("Showing 1 doctor")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Sunday Care" }),
    ).toBeVisible();

    await filterSelect(page, "Availability").selectOption(
      "Available this week",
    );
    await applyBtn.click();
    await expect(listing.getByText("Showing 2 doctors")).toBeVisible();
  });

  test("Timezone boundary evaluates Today and Weekend in each doctor's configured timezone", async ({
    page,
  }) => {
    // Friday 20:00 UTC == Saturday 01:30 IST (Asia/Kolkata) == Friday 15:00 EST (America/New_York)
    await page.clock.install({ time: new Date(TZ_BOUNDARY_FRI_UTC) });
    const istDocId = "66666666-6666-6666-6666-666666666661";
    const estDocId = "66666666-6666-6666-6666-666666666662";
    const estSatDocId = "66666666-6666-6666-6666-666666666663";

    await mockFindDoctorsApis(
      page,
      [
        {
          id: istDocId,
          full_name: "Dr. India Zone",
          specialty: "Cardiology",
          clinic_name: "Bengaluru Clinic",
          fee_paise: 50000,
          total_payable_paise: 50000,
          currency: "INR",
          timezone: "Asia/Kolkata",
          supported_languages: ["English"],
          approved_for_consultation: true,
        },
        {
          id: estDocId,
          full_name: "Dr. Newyork Friday",
          specialty: "Cardiology",
          clinic_name: "NYC Clinic",
          fee_paise: 50000,
          total_payable_paise: 50000,
          currency: "USD",
          timezone: "America/New_York",
          supported_languages: ["English"],
          approved_for_consultation: true,
        },
        {
          id: estSatDocId,
          full_name: "Dr. Newyork Saturday",
          specialty: "Cardiology",
          clinic_name: "Brooklyn Clinic",
          fee_paise: 50000,
          total_payable_paise: 50000,
          currency: "USD",
          timezone: "America/New_York",
          supported_languages: ["English"],
          approved_for_consultation: true,
        },
      ],
      {
        [istDocId]: [
          {
            id: "tz-ist-sat",
            doctor_id: istDocId,
            starts_at: "2026-12-25T21:00:00.000Z", // Sat 02:30 AM IST -> Today + Weekend + This Week
            ends_at: "2026-12-25T21:30:00.000Z",
            timezone: "Asia/Kolkata",
          },
        ],
        [estDocId]: [
          {
            id: "tz-est-fri",
            doctor_id: estDocId,
            starts_at: "2026-12-25T21:00:00.000Z", // Fri 04:00 PM EST -> Today + This Week, NOT Weekend
            ends_at: "2026-12-25T21:30:00.000Z",
            timezone: "America/New_York",
          },
        ],
        [estSatDocId]: [
          {
            id: "tz-est-sat",
            doctor_id: estSatDocId,
            starts_at: "2026-12-26T06:00:00.000Z", // Sat 01:00 AM EST -> Weekend + This Week, NOT Today
            ends_at: "2026-12-26T06:30:00.000Z",
            timezone: "America/New_York",
          },
        ],
      },
    );

    await page.goto("/find-doctors");
    const listing = page.getByRole("region", {
      name: "Available Doctors Listing",
    });
    const applyBtn = page.getByRole("button", { name: /Apply Filters/i });

    // Available today: IST Sat doc + EST Fri doc (excludes EST Sat doc because it's tomorrow in NYC)
    await filterSelect(page, "Availability").selectOption("Available today");
    await applyBtn.click();
    await expect(listing.getByText("Showing 2 doctors")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. India Zone" }),
    ).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Newyork Friday" }),
    ).toBeVisible();

    // Weekend availability: IST Sat doc + EST Sat doc (excludes EST Fri doc even though UTC instant is same as IST Sat!)
    await filterSelect(page, "Availability").selectOption(
      "Weekend availability",
    );
    await applyBtn.click();
    await expect(listing.getByText("Showing 2 doctors")).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. India Zone" }),
    ).toBeVisible();
    await expect(
      listing.getByRole("button", { name: "Dr. Newyork Saturday" }),
    ).toBeVisible();
  });
});
