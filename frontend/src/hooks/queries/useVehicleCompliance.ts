import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import type { VehicleCompliance } from '@/types/compliance'

/**
 * What the vehicle's country asks of it (#211): the low-emission-zone class,
 * the next periodic inspection, the Euro class. Read-only and cheap. A vehicle
 * save on the vehicle page (`handleVehicleUpdated`) and every reminder or
 * service visit write (`invalidateMaintenanceQueries`) invalidate
 * `['vehicle-compliance', vin]`.
 */
export function useVehicleCompliance(vin: string | null | undefined) {
  return useQuery({
    queryKey: ['vehicle-compliance', vin ?? null],
    queryFn: async () => {
      const { data } = await api.get<VehicleCompliance>(`/vehicles/${vin}/compliance`)
      return data
    },
    enabled: !!vin,
  })
}
