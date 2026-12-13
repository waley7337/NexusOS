/** Maps employee form values to the create/update API payload. */
import { emptyToNull, type EmployeeFormValues } from "../schemas/employeeSchema";

export function formValuesToPayload(
  values: EmployeeFormValues,
  currentUserId: string | null,
  isEdit: boolean,
) {
  const base = {
    employeeNumber: values.employeeNumber.trim(),
    department: emptyToNull(values.department),
    managerId: values.managerId ? values.managerId : null,
    hireDate: emptyToNull(values.hireDate),
    salaryGrade: emptyToNull(values.salaryGrade),
    employmentType: values.employmentType,
    status: values.status,
  };

  if (isEdit) {
    return {
      ...base,
      firstName: emptyToNull(values.firstName),
      lastName: emptyToNull(values.lastName),
      workEmail: emptyToNull(values.workEmail),
    };
  }

  if (values.mode === "linked" && currentUserId) {
    return {
      ...base,
      userId: currentUserId,
    };
  }

  return {
    ...base,
    userId: null,
    firstName: values.firstName?.trim() ?? "",
    lastName: values.lastName?.trim() ?? "",
    workEmail: emptyToNull(values.workEmail),
  };
}
