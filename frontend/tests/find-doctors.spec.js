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

function makeIsoPlusMinutes(minutesFromNow) {
  return new Date(Date.now() + minutesFromNow * 60_000).toISOString();
}

function makeNextWeekendIso() {
  const dt = new Date();
  const daysToSaturday = (6 - dt.getUTCDay() + 7) % 7 || 7;
  // Ensure it's also strictly beyond 7 days if we want to distinguish from "this week"
  const offset = daysToSaturday <= 7 ? daysToSaturday + 7 : daysToSaturday;
  dt.setUTCDate(dt.getUTCDate() + offset);
  dt.setUTCHours(6, 0, 0, 0); // 11:30 AM IST on Saturday
  return dt.toISOString();
}

function makeFutureWeekdayIso(daysAhead) {
  const dt = new Date();
  dt.setUTCDate(dt.getUTCDate() + daysAhead);
  const dow = dt.getUTCDay();
  if (dow === 6) dt.setUTCDate(dt.getUTCDate() + 2);
  if (dow === 0) dt.setUTCDate(dt.getUTCDate() + 1);
  dt.setUTCHours(5, 0, 0, 0); // 10:30 AM IST on a weekday
  return dt.toISOString();
}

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
    const docId = "22222222-2222-2222-2222-222222222222";
    const profileBio =
      "Senior consultant specializing in preventive cardiology and hypertension.";
    const slotStart = makeIsoPlusMinutes(120);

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
            ends_at: makeIsoPlusMinutes(150),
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

  test("supports search, specialty, language, availability filters, sorting, and reset", async ({
    page,
  }) => {
    const todayDocId = "33333333-3333-3333-3333-333333333331";
    const weekDocId = "33333333-3333-3333-3333-333333333332";
    const weekendDocId = "33333333-3333-3333-3333-333333333333";
    const noFeeDocId = "33333333-3333-3333-3333-333333333334";

    const todaySlot = makeIsoPlusMinutes(60);
    const weekdaySlot = makeFutureWeekdayIso(3);
    const weekendSlot = makeNextWeekendIso();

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
            ends_at: makeIsoPlusMinutes(90),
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
});
